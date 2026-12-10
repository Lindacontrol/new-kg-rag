"""公开资料采集管线（开发者工具链）。

对应需求 FR-COL-01~09。**只读公开网页，不写正式库、不调用模型。**

模块划分：

- :mod:`app.domain.collection.config`   —— 来源注册表模型与离线校验（FR-COL-01）
- :mod:`app.domain.collection.fetcher`  —— 受控 HTTP 采集器（FR-COL-03/04/07）
- :mod:`app.domain.collection.discover` —— 目录发现与候选提取（FR-COL-02）
- :mod:`app.domain.collection.quarantine` —— 隔离区落盘与指纹去重（FR-COL-03/04）
- :mod:`app.domain.collection.screen`   —— 候选筛选与事件归并口径（FR-COL-06）
- :mod:`app.domain.collection.isolation` —— 隔离与来源绑定自检（FR-COL-08）
"""

from __future__ import annotations
