"""Explicitly rebuild and display the local owner's full personal profile."""

import os
import sys

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from personal.style_analyzer import StyleAnalyzer


def main():
    def progress(stage, text):
        print(text, flush=True)

    try:
        style = StyleAnalyzer(progress=progress).sync_from_storage(force=True)
    except (OSError, ValueError) as exc:
        raise SystemExit(f"个人画像未更新，原有画像已保留。{exc}") from None
    if not style.is_empty():
        print(style.get_profile_text(include_samples=True))
        print(f"\n上次更新于 {style.updated_time}")


if __name__ == "__main__":
    main()
