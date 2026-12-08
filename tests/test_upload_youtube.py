import ast
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
SOURCE = (ROOT / "scripts/upload_youtube.py").read_text(encoding="utf-8")
TREE = ast.parse(SOURCE)
FUNCTION = next(
    node for node in TREE.body
    if isinstance(node, ast.FunctionDef) and node.name == "build_video_title"
)
NAMESPACE = {}
exec(compile(ast.Module(body=[FUNCTION], type_ignores=[]), "upload_youtube.py", "exec"), NAMESPACE)
build_video_title = NAMESPACE["build_video_title"]


class YouTubeTitleFallbackTests(unittest.TestCase):
    def test_generic_short_title_uses_reserved_topic(self):
        title = build_video_title(
            {"title": "حلقة جديدة من اللقطة | Short"},
            "إزاي رمز QR ممكن يسرق بياناتك؟ استخدام آمن في ثواني",
            suffix=" | Short",
        )
        self.assertEqual(title, "إزاي رمز QR ممكن يسرق بياناتك؟ استخدام آمن في ثواني | Short")

    def test_specific_generated_title_is_preserved(self):
        title = build_video_title(
            {"title": "ليه رموز QR ممكن تكون خطيرة؟"},
            "موضوع آخر",
            suffix=" | Short",
        )
        self.assertEqual(title, "ليه رموز QR ممكن تكون خطيرة؟ | Short")

    def test_generic_title_fails_closed_without_topic(self):
        with self.assertRaises(RuntimeError):
            build_video_title({"title": "حلقة جديدة من اللقطة"}, "")


if __name__ == "__main__":
    unittest.main()
