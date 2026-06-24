import json
import os
import re
from urllib.parse import unquote, urlparse

import requests
from loguru import logger

from app.config import config
from app.models import const
from app.models.schema import MaterialInfo
from app.utils import file_security, utils

_METADATA_FILENAME = "materials.json"
_ALLOWED_EXTENSIONS = {
    *const.FILE_TYPE_VIDEOS,
    *const.FILE_TYPE_IMAGES,
    "avi",
    "flv",
}
_TAG_SPLIT_RE = re.compile(r"[,，;；\n\r]+")


def local_videos_dir() -> str:
    return utils.storage_dir("local_videos", create=True)


def metadata_path() -> str:
    return os.path.join(local_videos_dir(), _METADATA_FILENAME)


def _split_values(value) -> list[str]:
    if not value:
        return []
    if isinstance(value, str):
        parts = _TAG_SPLIT_RE.split(value)
    else:
        parts = []
        for item in value:
            parts.extend(_split_values(item))
    values = []
    for part in parts:
        clean_part = str(part).strip()
        if clean_part and clean_part not in values:
            values.append(clean_part)
    return values


def split_tags(value) -> list[str]:
    return _split_values(value)


def _read_metadata() -> dict:
    path = metadata_path()
    if not os.path.exists(path):
        return {"materials": []}
    try:
        with open(path, "r", encoding="utf-8") as fp:
            data = json.load(fp)
    except Exception as exc:
        logger.warning(f"failed to read local material metadata: {str(exc)}")
        return {"materials": []}
    if not isinstance(data, dict):
        return {"materials": []}
    materials = data.get("materials")
    if not isinstance(materials, list):
        data["materials"] = []
    return data


def _write_metadata(data: dict):
    os.makedirs(local_videos_dir(), exist_ok=True)
    with open(metadata_path(), "w", encoding="utf-8") as fp:
        fp.write(utils.to_json(data))


def _normalize_text(value: str) -> str:
    return str(value or "").strip().lower()


def _is_allowed_material_file(filename: str) -> bool:
    ext = utils.parse_extension(filename).lower()
    return ext in _ALLOWED_EXTENSIONS


def _safe_existing_filename(filename: str) -> str:
    resolved_path = file_security.resolve_path_within_directory(
        local_videos_dir(), filename
    )
    return os.path.basename(resolved_path)


def register_material(
    file_path: str, brand: str = "", tags=None, source_url: str = ""
) -> dict:
    filename = _safe_existing_filename(file_path)
    if not _is_allowed_material_file(filename):
        raise ValueError(f"unsupported local material file type: {filename}")

    data = _read_metadata()
    materials = data["materials"]
    existing = next(
        (item for item in materials if item.get("file") == filename),
        None,
    )
    record = existing if existing is not None else {"file": filename}
    record.update(
        {
            "file": filename,
            "brand": str(brand or "").strip(),
            "tags": split_tags(tags),
            "source_url": str(source_url or "").strip(),
        }
    )
    if existing is None:
        materials.append(record)
    _write_metadata(data)
    return record


def _record_matches(record: dict, brand: str = "", tags=None, files=None) -> bool:
    requested_files = {os.path.basename(file) for file in (files or []) if file}
    filename = record.get("file", "")
    if requested_files and filename not in requested_files:
        return False

    requested_brand = _normalize_text(brand)
    record_brand = _normalize_text(record.get("brand", ""))
    if (
        requested_brand
        and requested_brand not in record_brand
        and record_brand not in requested_brand
    ):
        return False

    requested_tags = [_normalize_text(tag) for tag in split_tags(tags)]
    record_tags = [_normalize_text(tag) for tag in split_tags(record.get("tags", []))]
    searchable_text = " ".join([record_brand, filename.lower(), *record_tags])
    for tag in requested_tags:
        if tag and tag not in searchable_text:
            return False

    return True


def list_material_records(
    brand: str = "",
    tags=None,
    files=None,
    include_unregistered: bool = True,
) -> list[dict]:
    data = _read_metadata()
    records_by_file = {}
    for raw_record in data.get("materials", []):
        if not isinstance(raw_record, dict):
            continue
        filename = raw_record.get("file", "")
        if not filename:
            continue
        try:
            safe_filename = _safe_existing_filename(filename)
        except ValueError:
            continue
        if not _is_allowed_material_file(safe_filename):
            continue
        record = dict(raw_record)
        record["file"] = safe_filename
        record.setdefault("brand", "")
        record["tags"] = split_tags(record.get("tags", []))
        records_by_file[safe_filename] = record

    if include_unregistered:
        for filename in sorted(os.listdir(local_videos_dir())):
            if filename == _METADATA_FILENAME or not _is_allowed_material_file(filename):
                continue
            try:
                safe_filename = _safe_existing_filename(filename)
            except ValueError:
                continue
            records_by_file.setdefault(
                safe_filename,
                {"file": safe_filename, "brand": "", "tags": [], "source_url": ""},
            )

    records = [
        record
        for record in records_by_file.values()
        if _record_matches(record, brand=brand, tags=tags, files=files)
    ]
    records.sort(key=lambda item: item.get("file", "").lower())
    return records


def materials_from_library(brand: str = "", tags=None, files=None) -> list[MaterialInfo]:
    return [
        MaterialInfo(provider="local", url=record["file"], duration=0)
        for record in list_material_records(brand=brand, tags=tags, files=files)
    ]


def _filename_from_url(url: str) -> str:
    parsed = urlparse(url)
    filename = os.path.basename(unquote(parsed.path)).strip()
    ext = utils.parse_extension(filename).lower()
    if filename and ext in _ALLOWED_EXTENSIONS:
        return filename
    return f"url-{utils.md5(url)}.mp4"


def import_material_url(url: str, brand: str = "", tags=None) -> MaterialInfo:
    parsed = urlparse(str(url or "").strip())
    if parsed.scheme not in {"http", "https"}:
        raise ValueError("only http/https material URLs are supported")

    filename = _filename_from_url(parsed.geturl())
    if not _is_allowed_material_file(filename):
        raise ValueError(f"unsupported local material file type: {filename}")

    save_path = os.path.join(local_videos_dir(), filename)
    response = requests.get(
        parsed.geturl(),
        stream=True,
        proxies=config.proxy,
        verify=config.app.get("tls_verify", True),
        timeout=(30, 240),
    )
    response.raise_for_status()
    with open(save_path, "wb") as fp:
        for chunk in response.iter_content(chunk_size=1024 * 1024):
            if chunk:
                fp.write(chunk)

    if not os.path.exists(save_path) or os.path.getsize(save_path) <= 0:
        raise ValueError("downloaded material is empty")

    register_material(save_path, brand=brand, tags=tags, source_url=parsed.geturl())
    return MaterialInfo(provider="local", url=filename, duration=0)


def import_material_urls(urls, brand: str = "", tags=None) -> list[MaterialInfo]:
    materials = []
    for url in _split_values(urls):
        try:
            materials.append(import_material_url(url, brand=brand, tags=tags))
        except Exception as exc:
            logger.warning(f"failed to import local material URL {url}: {str(exc)}")
    return materials
