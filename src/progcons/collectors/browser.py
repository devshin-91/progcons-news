from __future__ import annotations

from ..normalizer import RawArticle
from .base import Collector


class BrowserCollector(Collector):
    def collect(self) -> list[RawArticle]:
        raise RuntimeError(
            "SEC-07: browser 수집은 비활성화되었습니다. 격리된 브라우저와 별도 egress 정책을 적용한 뒤 활성화하세요."
        )
