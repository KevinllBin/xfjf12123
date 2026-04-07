#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
处理 Word 自动编号题库并追加写入 SQLite。

适用场景：
- 题号不是正文文本，而是 Word 自带的自动编号
- 题干、选项、答案分别在独立段落中

示例格式：
1. 林某驾车以110公里/小时的速度在城市道路行驶，与一辆机动车追尾后弃车逃离被群众拦下。
   经鉴定，事发时林某血液中的酒精浓度为135.8毫克/百毫升。林某的主要违法行为是什么？
A、醉酒驾驶
B、超速驾驶
C、疲劳驾驶
D、肇事逃逸
答案：ABD

写入数据库字段：
- id INTEGER PRIMARY KEY AUTOINCREMENT
- question_text TEXT NOT NULL
- answer_text TEXT
"""

from __future__ import annotations

import re
import sqlite3
import sys
from pathlib import Path
from typing import Dict, List, Optional


BASE_DIR = Path(__file__).resolve().parent
DOCX_PATH = BASE_DIR / "选择.docx"
DB_PATH = BASE_DIR / "question_bank.db"

ANSWER_RE = re.compile(r"^\s*(参考答案|正确答案|答案|答案解析|解析|分析)\s*[：:]\s*(.*)$")
OPTION_RE = re.compile(r"^\s*([A-D]|Y|N)\s*[、,，:：\.．]\s*(.+)$", re.IGNORECASE)


def clean_line(text: str) -> str:
    """
    统一清洗段落文本，去掉多余空白。
    """
    if not text:
        return ""
    text = text.replace("\u3000", " ")
    text = text.replace("\xa0", " ")
    text = re.sub(r"\s+", " ", text.strip())
    return text


def is_numbered_question_paragraph(paragraph) -> bool:
    """
    判断段落是否是 Word 自动编号的题干段落。

    核心判断：
    - 段落存在 numPr，通常说明它是 Word 列表/自动编号段落
    - 同时排除明显的选项行和答案行，避免误判
    """
    text = clean_line(paragraph.text)
    if not text:
        return False

    if is_answer_line(text) or looks_like_option_line(text):
        return False

    p_pr = getattr(paragraph._p, "pPr", None)
    if p_pr is None:
        return False

    num_pr = getattr(p_pr, "numPr", None)
    return num_pr is not None


def is_answer_line(text: str) -> bool:
    """
    判断是否为答案/解析行。
    """
    return bool(ANSWER_RE.match(text))


def normalize_answer_line(text: str) -> str:
    """
    将答案前缀统一成“参考答案：”。
    """
    text = clean_line(text)
    match = ANSWER_RE.match(text)
    if not match:
        return text
    return f"参考答案：{match.group(2).strip()}"


def looks_like_option_line(text: str) -> bool:
    """
    判断是否像选项行。

    兼容：
    - A、醉酒驾驶
    - B, 超速驾驶
    - C: 疲劳驾驶
    - D：肇事逃逸
    - Y、正确
    - N、错误
    """
    return bool(OPTION_RE.match(clean_line(text)))


def normalize_option_line(text: str) -> str:
    """
    将选项统一成“A:内容”这种形式，便于后续入库和查看。
    """
    text = clean_line(text)
    match = OPTION_RE.match(text)
    if not match:
        return text

    label = match.group(1).upper()
    content = match.group(2).strip()
    return f"{label}:{content}"


def extract_blocks_from_docx(docx_path: Path) -> List[List[str]]:
    """
    从 Word 文档中提取题目块。

    切分规则：
    - 遇到“自动编号段落”时，视为一题开始
    - 直到下一个自动编号段落出现前的内容，都归属于当前题
    """
    if not docx_path.exists():
        raise FileNotFoundError(f"未找到题库文件：{docx_path}")

    try:
        from docx import Document
    except ImportError as exc:
        raise RuntimeError(
            "缺少依赖 python-docx，请先执行 `pip install python-docx`。"
        ) from exc

    try:
        document = Document(str(docx_path))
    except Exception as exc:
        raise RuntimeError(f"读取 Word 文档失败：{docx_path}") from exc

    blocks: List[List[str]] = []
    current_block: List[str] = []

    for paragraph in document.paragraphs:
        text = clean_line(paragraph.text)
        if not text:
            continue

        if is_numbered_question_paragraph(paragraph):
            if current_block:
                blocks.append(current_block)
            current_block = [text]
            continue

        if current_block:
            current_block.append(text)

    if current_block:
        blocks.append(current_block)

    return blocks


def build_question_record(block: List[str]) -> Optional[Dict[str, str]]:
    """
    将题目块转成数据库记录。
    """
    if not block:
        return None

    question_lines: List[str] = []
    answer_lines: List[str] = []
    in_answer_section = False

    for line in block:
        if is_answer_line(line):
            in_answer_section = True
            answer_lines.append(normalize_answer_line(line))
            continue

        if in_answer_section:
            answer_lines.append(clean_line(line))
            continue

        if looks_like_option_line(line):
            question_lines.append(normalize_option_line(line))
        else:
            question_lines.append(clean_line(line))

    question_text = "\n".join(line for line in question_lines if line).strip()
    answer_text = "\n".join(line for line in answer_lines if line).strip()

    if not question_text:
        return None

    return {
        "question_text": question_text,
        "answer_text": answer_text,
    }


def parse_questions(docx_path: Path) -> List[Dict[str, str]]:
    """
    解析整个文档中的所有题目。
    """
    blocks = extract_blocks_from_docx(docx_path)
    questions: List[Dict[str, str]] = []

    for block in blocks:
        record = build_question_record(block)
        if record:
            questions.append(record)

    if not questions:
        raise ValueError("没有解析到任何题目，请确认题干使用的是 Word 自动编号。")

    return questions


def initialize_database(db_path: Path) -> None:
    """
    初始化数据库表。
    """
    try:
        with sqlite3.connect(db_path) as connection:
            cursor = connection.cursor()
            cursor.execute(
                """
                CREATE TABLE IF NOT EXISTS questions (
                    id INTEGER PRIMARY KEY AUTOINCREMENT,
                    question_text TEXT NOT NULL,
                    answer_text TEXT
                )
                """
            )
            connection.commit()
    except sqlite3.Error as exc:
        raise RuntimeError(f"初始化数据库失败：{db_path}") from exc


def save_questions_to_database(db_path: Path, questions: List[Dict[str, str]]) -> int:
    """
    将题目追加写入数据库。
    """
    try:
        with sqlite3.connect(db_path) as connection:
            cursor = connection.cursor()
            cursor.executemany(
                """
                INSERT INTO questions (question_text, answer_text)
                VALUES (?, ?)
                """,
                [(item["question_text"], item["answer_text"]) for item in questions],
            )
            connection.commit()
            return len(questions)
    except sqlite3.Error as exc:
        raise RuntimeError(f"写入数据库失败：{db_path}") from exc


def main() -> int:
    """
    主流程：
    1. 解析 Word 自动编号题库
    2. 追加写入 SQLite
    """
    try:
        questions = parse_questions(DOCX_PATH)
        initialize_database(DB_PATH)
        inserted_count = save_questions_to_database(DB_PATH, questions)

        print(f"处理完成，共解析 {len(questions)} 道题。")
        print(f"成功追加写入数据库记录数：{inserted_count}")
        print(f"数据库文件：{DB_PATH}")
        return 0

    except FileNotFoundError as exc:
        print(f"[文件错误] {exc}", file=sys.stderr)
    except ValueError as exc:
        print(f"[解析错误] {exc}", file=sys.stderr)
    except RuntimeError as exc:
        print(f"[运行错误] {exc}", file=sys.stderr)
    except KeyboardInterrupt:
        print("[中断] 脚本被手动终止。", file=sys.stderr)
    except Exception as exc:
        print(f"[未知错误] {exc}", file=sys.stderr)

    return 1


if __name__ == "__main__":
    sys.exit(main())
