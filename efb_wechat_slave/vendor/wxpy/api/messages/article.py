# coding: utf-8
from __future__ import annotations



class Article(object):
    def __init__(self) -> None:
        """
        公众号推送中的单篇文章内容 (一次可推送多篇)
        """

        # 标题
        self.title: str | None = None
        # 摘要
        self.summary: str | None = None
        # 文章 URL
        self.url: str | None = None
        # 封面图片 URL
        self.cover: str | None = None

    def __repr__(self) -> str:
        return self.__unicode__()

    def __unicode__(self) -> str:
        return '<{}: {}>'.format(self.__class__.__name__, self.title)

    def __hash__(self) -> int:
        return hash((Article, self.url))

    def __eq__(self, other: object) -> bool:
        return hash(self) == hash(other)

    def __cmp__(self, other: object) -> int:
        if hash(self) == hash(other):
            return 0
        return 1
