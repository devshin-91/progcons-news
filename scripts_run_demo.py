"""Print the synthetic portfolio fixture without touching a news database."""

from __future__ import annotations

from project_bootstrap import activate_local_src

activate_local_src()

from progcons.ui_support import demo_payload


def main() -> None:
    home, _, _, _ = demo_payload()
    for issue in home["top_issues"]:
        print(f"[가상 사례·{issue['category']}] {issue['display_score']:.2f} {issue['label']}")


if __name__ == "__main__":
    main()
