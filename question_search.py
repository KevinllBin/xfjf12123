#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
题库搜索工具

功能：
1. 从 SQLite 数据库 question_bank.db 读取题目
2. 使用 jieba 分词 + Whoosh 建立全文索引
3. 提供 search_question(ocr_text) 方法
4. 对 OCR 文本做清洗、去噪、归一化
5. 返回匹配度最高的前 3 道题及对应答案

依赖安装：
    pip install jieba whoosh

用法示例：
    from question_search import QuestionSearchEngine

    engine = QuestionSearchEngine()
    engine.build_index()

    results = engine.search_question("林某驾车以110公里小时的速度在城市道路行驶 与一辆机动车追尾后弃车逃离")
    for item in results:
        print(item["score"], item["question_text"], item["answer_text"])
"""

from __future__ import annotations

import re
import shutil
import sqlite3
from difflib import SequenceMatcher
from pathlib import Path
from typing import Dict, List, Sequence


BASE_DIR = Path(__file__).resolve().parent
DEFAULT_DB_PATH = BASE_DIR / "question_bank.db"
DEFAULT_INDEX_DIR = BASE_DIR / "question_index"


class QuestionSearchEngine:
    """
    题库搜索引擎。

    设计思路：
    1. 数据源来自 SQLite 的 questions 表
    2. Whoosh 负责第一轮全文检索召回
    3. difflib.SequenceMatcher 负责第二轮相似度重排
    4. OCR 文本会在检索前做清洗，减少空格、标点、全半角差异带来的影响
    """

    def __init__(self, db_path: Path | str = DEFAULT_DB_PATH, index_dir: Path | str = DEFAULT_INDEX_DIR):
        self.db_path = Path(db_path)
        self.index_dir = Path(index_dir)

    def _import_search_dependencies(self):
        """
        延迟导入第三方依赖。

        这样做的好处是：
        - 文件本身可以先被加载，不会因为环境没装依赖而在 import 阶段直接报错
        - 真正构建索引或搜索时，再给出清晰的安装提示
        """
        try:
            import jieba  # type: ignore
            from whoosh import index
            from whoosh.fields import ID, NUMERIC, STORED, TEXT, Schema
            from whoosh.qparser import MultifieldParser, OrGroup
        except ImportError as exc:
            raise RuntimeError(
                "缺少依赖，请先执行 `pip install jieba whoosh`。"
            ) from exc

        return jieba, index, ID, NUMERIC, STORED, TEXT, Schema, MultifieldParser, OrGroup

    @staticmethod
    def normalize_text(text: str) -> str:
        """
        清洗输入文本，尽量抵抗 OCR 噪声。

        处理内容：
        - 去掉多余空格、换行、制表符
        - 统一中英文标点
        - 去掉大部分无意义特殊符号
        - 统一全角/半角冒号、括号、顿号
        - 保留汉字、数字、英文字母和常见题目符号
        """
        if not text:
            return ""

        text = text.replace("\u3000", " ")
        text = text.replace("\xa0", " ")
        text = text.replace("\r", " ")
        text = text.replace("\n", " ")
        text = text.replace("\t", " ")

        replacements = {
            "（": "(",
            "）": ")",
            "【": "[",
            "】": "]",
            "：": ":",
            "，": ",",
            "。": ".",
            "；": ";",
            "？": "?",
            "！": "!",
            "、": ",",
        }
        for source, target in replacements.items():
            text = text.replace(source, target)

        # 删除 OCR 常见噪声符号，但保留题目中常见的字母数字和基础标点。
        text = re.sub(r"[^\u4e00-\u9fffA-Za-z0-9\[\]\(\):,.;?!+\-/% ]+", " ", text)
        text = re.sub(r"\s+", " ", text).strip()

        return text

    @classmethod
    def compact_text(cls, text: str) -> str:
        """
        将文本进一步压缩成便于做近似匹配的形式。

        这个版本会删除空格和多数标点，用于计算字符串相似度。
        """
        text = cls.normalize_text(text)
        text = re.sub(r"[\s\[\]\(\):,.;?!+\-/%]+", "", text)
        return text.lower()

    def tokenize_for_index(self, text: str) -> str:
        """
        使用 jieba 对中文题目分词，并额外补充字符级 token。

        为什么同时保留两类 token：
        - jieba token 适合正常中文查询
        - 字符级 token 对 OCR 少量错字、漏字更稳一些
        """
        jieba, _, _, _, _, _, _, _, _ = self._import_search_dependencies()

        normalized = self.normalize_text(text)
        if not normalized:
            return ""

        words = [word.strip().lower() for word in jieba.cut_for_search(normalized) if word.strip()]
        compact = self.compact_text(normalized)
        char_tokens = list(compact)

        # 去重但保留顺序，避免索引文本过度膨胀。
        seen = set()
        merged_tokens: List[str] = []
        for token in words + char_tokens:
            if token and token not in seen:
                seen.add(token)
                merged_tokens.append(token)

        return " ".join(merged_tokens)

    def _open_or_create_index(self):
        """
        打开或创建 Whoosh 索引目录。
        """
        _, index, ID, NUMERIC, STORED, TEXT, Schema, _, _ = self._import_search_dependencies()

        if not self.index_dir.exists():
            self.index_dir.mkdir(parents=True, exist_ok=True)

        schema = Schema(
            row_id=NUMERIC(stored=True, unique=True),
            question_text=STORED,
            answer_text=STORED,
            searchable_text=TEXT(stored=False),
            compact_text=ID(stored=True),
        )

        if index.exists_in(str(self.index_dir)):
            return index.open_dir(str(self.index_dir))

        return index.create_in(str(self.index_dir), schema)

    def _load_questions_from_db(self) -> List[Dict[str, str]]:
        """
        从 SQLite 读取所有题目。
        """
        if not self.db_path.exists():
            raise FileNotFoundError(f"未找到数据库文件：{self.db_path}")

        try:
            with sqlite3.connect(self.db_path) as connection:
                connection.row_factory = sqlite3.Row
                cursor = connection.cursor()
                cursor.execute(
                    """
                    SELECT id, question_text, answer_text
                    FROM questions
                    WHERE question_text IS NOT NULL
                    ORDER BY id ASC
                    """
                )
                rows = cursor.fetchall()
        except sqlite3.Error as exc:
            raise RuntimeError(f"读取数据库失败：{self.db_path}") from exc

        questions: List[Dict[str, str]] = []
        for row in rows:
            questions.append(
                {
                    "id": row["id"],
                    "question_text": row["question_text"] or "",
                    "answer_text": row["answer_text"] or "",
                }
            )

        if not questions:
            raise ValueError("数据库中没有可用于建立索引的题目。")

        return questions

    def build_index(self, rebuild: bool = True) -> int:
        """
        构建或重建 Whoosh 索引。

        参数：
            rebuild=True:
                清空旧索引并全量重建，适合题库新增后重新同步。
        """
        questions = self._load_questions_from_db()

        if rebuild and self.index_dir.exists():
            shutil.rmtree(self.index_dir)

        ix = self._open_or_create_index()
        writer = ix.writer()

        for item in questions:
            question_text = item["question_text"]
            answer_text = item["answer_text"]
            combined_text = f"{question_text} {answer_text}".strip()

            writer.update_document(
                row_id=int(item["id"]),
                question_text=question_text,
                answer_text=answer_text,
                searchable_text=self.tokenize_for_index(combined_text),
                compact_text=self.compact_text(combined_text),
            )

        writer.commit()
        return len(questions)

    def _fetch_candidates(self, ocr_text: str, limit: int = 30) -> List[Dict[str, object]]:
        """
        用 Whoosh 先召回一批候选题目。
        """
        _, _, _, _, _, _, _, MultifieldParser, OrGroup = self._import_search_dependencies()

        normalized = self.normalize_text(ocr_text)
        compact_query = self.compact_text(ocr_text)
        tokenized_query = self.tokenize_for_index(ocr_text)

        if not tokenized_query:
            return []

        ix = self._open_or_create_index()
        parser = MultifieldParser(["searchable_text"], schema=ix.schema, group=OrGroup.factory(0.9))
        query = parser.parse(tokenized_query)

        candidates: List[Dict[str, object]] = []
        with ix.searcher() as searcher:
            results = searcher.search(query, limit=limit)
            for hit in results:
                candidates.append(
                    {
                        "id": hit["row_id"],
                        "question_text": hit["question_text"],
                        "answer_text": hit["answer_text"],
                        "whoosh_score": float(hit.score),
                        "compact_query": compact_query,
                        "normalized_query": normalized,
                    }
                )

        return candidates

    @staticmethod
    def _similarity(a: str, b: str) -> float:
        """
        计算两个字符串的相似度，范围 0 到 1。
        """
        if not a or not b:
            return 0.0
        return SequenceMatcher(None, a, b).ratio()

    def _rerank_candidates(self, candidates: Sequence[Dict[str, object]], ocr_text: str) -> List[Dict[str, object]]:
        """
        对候选题目进行二次重排。

        综合分数：
        - 60% 字符串相似度
        - 30% Whoosh 召回分数
        - 10% 前缀/包含命中奖励
        """
        compact_query = self.compact_text(ocr_text)
        reranked: List[Dict[str, object]] = []

        max_whoosh_score = max((float(item["whoosh_score"]) for item in candidates), default=1.0)
        if max_whoosh_score <= 0:
            max_whoosh_score = 1.0

        for item in candidates:
            question_text = str(item["question_text"])
            answer_text = str(item["answer_text"])

            compact_question = self.compact_text(question_text)
            compact_all = self.compact_text(f"{question_text} {answer_text}")

            question_similarity = self._similarity(compact_query, compact_question)
            overall_similarity = self._similarity(compact_query, compact_all)

            normalized_whoosh_score = float(item["whoosh_score"]) / max_whoosh_score

            prefix_bonus = 0.0
            if compact_question.startswith(compact_query[: min(len(compact_query), 8)]):
                prefix_bonus += 0.05
            if compact_query and compact_query in compact_question:
                prefix_bonus += 0.05

            final_score = (
                0.45 * question_similarity
                + 0.15 * overall_similarity
                + 0.30 * normalized_whoosh_score
                + 0.10 * min(prefix_bonus / 0.10, 1.0)
            )

            reranked.append(
                {
                    "id": item["id"],
                    "question_text": question_text,
                    "answer_text": answer_text,
                    "score": round(final_score, 4),
                    "question_similarity": round(question_similarity, 4),
                    "whoosh_score": round(float(item["whoosh_score"]), 4),
                }
            )

        reranked.sort(key=lambda x: (-float(x["score"]), int(x["id"])))
        return reranked

    def search_question(self, ocr_text: str, top_k: int = 3) -> List[Dict[str, object]]:
        """
        搜索 OCR 文本最可能对应的题目。

        参数：
            ocr_text: OCR 识别得到的一段文本，允许有错别字、漏字、多余空格、特殊符号
            top_k: 返回前几条结果，默认 3

        返回示例：
            [
                {
                    "id": 123,
                    "score": 0.9132,
                    "question_text": "...",
                    "answer_text": "参考答案：C"
                }
            ]
        """
        cleaned = self.normalize_text(ocr_text)
        if not cleaned:
            return []

        # 如果索引目录不存在，自动建一次，避免第一次使用还得手动调用 build_index。
        if not self.index_dir.exists() or not any(self.index_dir.iterdir()):
            self.build_index(rebuild=True)

        candidates = self._fetch_candidates(cleaned, limit=max(20, top_k * 10))
        if not candidates:
            return []

        reranked = self._rerank_candidates(candidates, cleaned)
        return reranked[:top_k]


def search_question(ocr_text: str, db_path: Path | str = DEFAULT_DB_PATH) -> List[Dict[str, object]]:
    """
    便捷函数版本。

    如果你不想手动实例化类，可以直接调用这个函数。
    """
    engine = QuestionSearchEngine(db_path=db_path)
    return engine.search_question(ocr_text)


if __name__ == "__main__":
    engine = QuestionSearchEngine()
    indexed_count = engine.build_index(rebuild=True)
    print(f"索引构建完成，共写入 {indexed_count} 道题。")

    sample = "林某驾车以110公里小时的速度在城市道路行驶 与一辆机动车追尾后弃车逃离被群众拦下"
    print("示例查询：", sample)
    for result in engine.search_question(sample, top_k=3):
        print("-" * 50)
        print(f"ID: {result['id']}")
        print(f"得分: {result['score']}")
        print(result["question_text"])
        print(result["answer_text"])
