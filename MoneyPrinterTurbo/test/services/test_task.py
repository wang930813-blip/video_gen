import os
import sys
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

# add project root to python path
sys.path.insert(0, str(Path(__file__).parent.parent.parent))

from app.utils import utils
from app.services import task as tm
from app.models.schema import MaterialInfo, VideoParams

resources_dir = os.path.join(os.path.dirname(os.path.dirname(__file__)), "resources")

class TestTaskService(unittest.TestCase):
    def setUp(self):
        pass
    
    def tearDown(self):
        pass

    def test_generate_script_forwards_advanced_prompt_options(self):
        """
        任务生成入口和 WebUI/API 共用 VideoParams。这里验证自动生成文案时，
        高级提示词参数会继续传到 LLM 服务层，避免只在 /scripts 接口生效。
        """
        params = VideoParams(
            video_subject="咖啡",
            video_script="",
            video_language="zh-CN",
            paragraph_number=2,
            video_script_prompt="语气轻松",
            custom_system_prompt="Only write short narration.",
        )

        with patch.object(tm.llm, "generate_script", return_value="生成的文案") as generate:
            result = tm.generate_script("task-id", params)

        self.assertEqual(result, "生成的文案")
        generate.assert_called_once_with(
            video_subject="咖啡",
            language="zh-CN",
            paragraph_number=2,
            video_script_prompt="语气轻松",
            custom_system_prompt="Only write short narration.",
        )

    def test_manual_chinese_terms_are_optimized_for_english_stock_video_search(self):
        """
        用户手填中文精准关键词时,服务层不能把中文词直接发给 Pexels/Pixabay/Coverr。
        素材站英文检索更稳定,这里应先让 LLM 转成英文 stock-video search terms,
        并把排除词一起传入提示词约束结果。
        """
        params = SimpleNamespace(
            video_subject="收小麦",
            video_terms="收割小麦，联合收割机，金色麦田",
            video_negative_terms="苹果，摘花",
        )
        captured_prompt = {}

        def fake_generate_response(prompt):
            captured_prompt["prompt"] = prompt
            return '["wheat harvest combine harvester", "golden wheat field", "wheat close up"]'

        with patch.object(tm.llm, "_generate_response", side_effect=fake_generate_response):
            terms = tm.generate_terms(
                "task-id",
                params,
                "农民驾驶联合收割机收割成熟的小麦，金色麦浪铺满田野。",
            )

        self.assertEqual(
            terms,
            [
                "wheat harvest combine harvester",
                "golden wheat field",
                "wheat close up",
            ],
        )
        self.assertIn("收割小麦", captured_prompt["prompt"])
        self.assertIn("苹果", captured_prompt["prompt"])
        self.assertIn("English", captured_prompt["prompt"])

    def test_auto_terms_respect_negative_terms(self):
        """
        用户未手填精准关键词、只填写排除词时,自动生成的素材搜索词也必须再次优化,
        否则排除词在 WebUI 中看似生效,实际不会影响 Pexels/Pixabay/Coverr 检索。
        """
        params = SimpleNamespace(
            video_subject="收小麦",
            video_terms="",
            video_negative_terms="苹果，摘花",
        )
        captured_prompt = {}

        def fake_generate_response(prompt):
            captured_prompt["prompt"] = prompt
            return '["wheat harvest combine harvester", "golden wheat field"]'

        with patch.object(
            tm.llm,
            "generate_terms",
            return_value=["wheat harvest", "apple picking"],
        ), patch.object(
            tm.llm, "_generate_response", side_effect=fake_generate_response
        ):
            terms = tm.generate_terms(
                "task-id",
                params,
                "农民驾驶联合收割机收割成熟的小麦，金色麦浪铺满田野。",
            )

        self.assertEqual(
            terms,
            ["wheat harvest combine harvester", "golden wheat field"],
        )
        self.assertIn("apple picking", captured_prompt["prompt"])
        self.assertIn("苹果", captured_prompt["prompt"])

    def test_local_materials_can_be_selected_from_library_by_brand(self):
        """
        品牌内容不能依赖公开视频素材站猜测。local 模式应能在未临时上传素材时,
        根据本地素材库 metadata 选择指定品牌/素材包的文件。
        """
        local_videos_dir = utils.storage_dir("local_videos", create=True)
        metadata_path = os.path.join(local_videos_dir, "materials.json")
        porsche_file = os.path.join(local_videos_dir, "porsche-911.mp4")
        bmw_file = os.path.join(local_videos_dir, "bmw-m3.mp4")

        previous_metadata = None
        if os.path.exists(metadata_path):
            with open(metadata_path, "r", encoding="utf-8") as fp:
                previous_metadata = fp.read()

        try:
            Path(porsche_file).write_bytes(b"fake")
            Path(bmw_file).write_bytes(b"fake")
            with open(metadata_path, "w", encoding="utf-8") as fp:
                fp.write(
                    utils.to_json(
                        {
                            "materials": [
                                {
                                    "file": "porsche-911.mp4",
                                    "brand": "保时捷",
                                    "tags": ["911", "跑车"],
                                },
                                {
                                    "file": "bmw-m3.mp4",
                                    "brand": "宝马",
                                    "tags": ["m3", "跑车"],
                                },
                            ]
                        }
                    )
                )

            params = SimpleNamespace(
                video_source="local",
                video_materials=[],
                local_material_brand="保时捷",
                local_material_tags="跑车",
                video_clip_duration=3,
            )

            with patch.object(
                tm.video,
                "preprocess_video",
                side_effect=lambda materials, clip_duration: materials,
            ) as preprocess:
                materials = tm.get_video_materials(
                    "task-id", params, video_terms=[], audio_duration=10
                )

            self.assertEqual(materials, ["porsche-911.mp4"])
            preprocess.assert_called_once()
        finally:
            for file_path in (porsche_file, bmw_file):
                if os.path.exists(file_path):
                    os.remove(file_path)
            if previous_metadata is None:
                if os.path.exists(metadata_path):
                    os.remove(metadata_path)
            else:
                with open(metadata_path, "w", encoding="utf-8") as fp:
                    fp.write(previous_metadata)

    def test_local_materials_can_mix_online_materials(self):
        """
        本地素材模式开启混合后,应保留本地素材为主,并按剩余比例下载网络素材补充镜头。
        """
        params = SimpleNamespace(
            video_source="local",
            video_materials=[
                MaterialInfo(provider="local", url="local-brand-shot.mp4", duration=0)
            ],
            local_material_mix_enabled=True,
            local_material_mix_ratio=70,
            local_material_online_source="pexels",
            local_material_brand="保时捷",
            local_material_tags="911",
            local_material_files=None,
            video_clip_duration=5,
            video_aspect="9:16",
            video_concat_mode="random",
            video_count=1,
        )

        with patch.object(
            tm.video,
            "preprocess_video",
            side_effect=lambda materials, clip_duration: materials,
        ), patch.object(
            tm.material,
            "download_videos",
            return_value=["network-b-roll.mp4"],
        ) as download:
            materials = tm.get_video_materials(
                "task-id",
                params,
                video_terms=["wheat harvest"],
                audio_duration=10,
            )

        self.assertEqual(materials, ["local-brand-shot.mp4", "network-b-roll.mp4"])
        download.assert_called_once()
        self.assertEqual(download.call_args.kwargs["source"], "pexels")
        self.assertEqual(download.call_args.kwargs["search_terms"], ["wheat harvest"])
        self.assertAlmostEqual(download.call_args.kwargs["audio_duration"], 3.0)

    def test_local_hybrid_mode_generates_terms(self):
        """
        local 模式默认不需要网络关键词；但开启混合网络素材后,必须生成关键词供素材站检索。
        """
        params = SimpleNamespace(
            video_source="local",
            local_material_mix_enabled=True,
            video_subject="收小麦",
            video_script="农民驾驶联合收割机收割成熟的小麦。",
            video_terms="收割小麦",
            video_negative_terms="苹果",
        )

        with patch.object(
            tm,
            "generate_terms",
            return_value=["wheat harvest combine harvester"],
        ) as generate_terms, patch.object(tm, "save_script_data"):
            result = tm.start("task-id", params, stop_at="terms")

        self.assertEqual(result["terms"], ["wheat harvest combine harvester"])
        generate_terms.assert_called_once()
    
    def test_task_local_materials(self):
        task_id = "00000000-0000-0000-0000-000000000000"
        video_materials=[]
        for i in range(1, 4):
            video_materials.append(MaterialInfo(
                provider="local",
                url=os.path.join(resources_dir, f"{i}.png"),
                duration=0
            ))

        params = VideoParams(
            video_subject="金钱的作用",
            video_script="金钱不仅是交换媒介，更是社会资源的分配工具。它能满足基本生存需求，如食物和住房，也能提供教育、医疗等提升生活品质的机会。拥有足够的金钱意味着更多选择权，比如职业自由或创业可能。但金钱的作用也有边界，它无法直接购买幸福、健康或真诚的人际关系。过度追逐财富可能导致价值观扭曲，忽视精神层面的需求。理想的状态是理性看待金钱，将其作为实现目标的工具而非终极目的。",
            video_terms="money importance, wealth and society, financial freedom, money and happiness, role of money",
            video_aspect="9:16",
            video_concat_mode="random",
            video_transition_mode="None",
            video_clip_duration=3,
            video_count=1,
            video_source="local",
            video_materials=video_materials,
            video_language="",
            voice_name="zh-CN-XiaoxiaoNeural-Female",
            voice_volume=1.0,
            voice_rate=1.0,
            bgm_type="random",
            bgm_file="",
            bgm_volume=0.2,
            subtitle_enabled=True,
            subtitle_position="bottom",
            custom_position=70.0,
            font_name="MicrosoftYaHeiBold.ttc",
            text_fore_color="#FFFFFF",
            text_background_color=True,
            font_size=60,
            stroke_color="#000000",
            stroke_width=1.5,
            n_threads=2,
            paragraph_number=1
        )
        result = tm.start(task_id=task_id, params=params)
        print(result)
    

if __name__ == "__main__":
    unittest.main()
