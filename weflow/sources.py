"""
默认数据源配置（首批）：
- 注意：部分源可能需要代理或会拒绝频繁爬取；这里只提供示例RSS，后续可按你的偏好调整。
"""

DEFAULT_RSS_SOURCES = [
    {"name": "ifanr", "url": "https://www.ifanr.com/feed"},
    {"name": "36kr", "url": "https://36kr.com/feed"},
    {"name": "nvidia_newsroom", "url": "https://nvidianews.nvidia.com/rss.xml"},
    {"name": "tsmc_news", "url": "https://www.tsmc.com/english/news/feeds/rss"},
    # 财联社RSS各频道不同，示例：
    {"name": "cls", "url": "https://www.cls.cn/rss"},
]

