#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
题库预处理脚本

用途：
1. 读取当前目录下的“题库.docx”
2. 使用 python-docx 提取段落文本
3. 按“题号开头”的规则切分题目
4. 将题目整理为统一结构：
   - question_text: 题干 + 选项
   - answer_text: 参考答案/答案解析
5. 将结果追加写入 SQLite 数据库 question_bank.db

适配的常见格式示例：

1.【单选题】驾驶机动车在雨天遇到撑雨伞和穿雨衣的行人在路边行走怎样礼让？
A:以正常速度行驶
B:加速从左侧绕行
C:提前减速鸣喇叭
D:临近鸣喇叭示意
参考答案：C

2.【多选题】驾驶机动车通过未设置交通信号灯的交叉路口时,下列说法正确的是什么?
A:...
B:...
C:...
D:...
参考答案：ABC

91.判断题。当你在单位院内驾车时，应低速行驶，避让行人，有限速标志的，按照限速标志行驶。
N:错误
Y:正确
参考答案：Y:正确

92.（单选题）驾驶机动车遇非机动车准备绕过停放的车辆时，以下做法正确的是什么？
A:...
B:...
C:...
D:...
参考答案：D。

129.你驾驶的机动车在高速上发生故障或交通事故无法正常行驶时，在确保安全的情况下，可以由同行的其他机动车拖曳或牵引。
Y:正确
N:错误
参考答案：N:错误。

依赖安装：
    pip install python-docx

运行方式：
    python preprocess_question_bank.py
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


QUESTION_START_RE = re.compile(r"^\s*(\d+)\s*[\.．、]\s*(.*)$")
ANSWER_LINE_RE = re.compile(r"^\s*(参考答案|正确答案|答案|答案解析|解析|分析)\s*[：:]\s*(.*)$")
OPTION_LINE_RE = re.compile(r"^\s*([A-D]|Y|N)\s*[：:]\s*(.+)$", re.IGNORECASE)


def extract_paragraph_texts(docx_path: Path) -> List[str]:
    """
    从 Word 文档中提取非空段落文本。

    说明：
    - 这里只读取普通段落，不处理表格。
    - 由于你后续会手动拆分题库，通常已经够用。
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

    paragraphs: List[str] = []
    for paragraph in document.paragraphs:
        text = clean_line(paragraph.text)
        if text:
            paragraphs.append(text)

    return paragraphs


def clean_line(text: str) -> str:
    """
    清洗单行文本，统一空白和中英文冒号格式。
    """
    if not text:
        return ""

    text = text.replace("\u3000", " ")
    text = text.replace("\xa0", " ")
    text = re.sub(r"\s+", " ", text.strip())
    return text


def parse_question_number(text: str) -> Optional[int]:
    """
    如果一行以题号开头，则返回题号；否则返回 None。

    例如：
    - 1.【单选题】......
    - 91.判断题。......
    - 129.你驾驶的机动车......
    """
    match = QUESTION_START_RE.match(text)
    if not match:
        return None
    return int(match.group(1))


def is_answer_line(text: str) -> bool:
    """
    判断当前行是否是答案/解析的起始行。
    """
    return bool(ANSWER_LINE_RE.match(text))


def looks_like_option_line(text: str) -> bool:
    """
    判断是否像选项行。

    支持：
    - A:内容
    - A：内容
    - B没有交通标志、标线控制时...
    - Y:正确
    - N:错误
    """
    if OPTION_LINE_RE.match(text):
        return True

    return bool(re.match(r"^\s*([A-D]|Y|N)(?![a-zA-Z])\s*.+$", text))


def normalize_option_line(text: str) -> str:
    """
    将选项统一成 “A:内容” 这种形式。

    这样可以兼容原文里漏写冒号的情况，例如：
    - B没有交通标志、标线控制时...
    """
    text = clean_line(text)

    match = OPTION_LINE_RE.match(text)
    if match:
        label = match.group(1).upper()
        content = match.group(2).strip()
        return f"{label}:{content}"

    match = re.match(r"^\s*([A-D]|Y|N)(?![a-zA-Z])\s*(.+)$", text, re.IGNORECASE)
    if match:
        label = match.group(1).upper()
        content = match.group(2).strip()
        return f"{label}:{content}"

    return text


def normalize_answer_line(text: str) -> str:
    """
    统一答案行前缀，保留原始答案内容。
    """
    text = clean_line(text)
    match = ANSWER_LINE_RE.match(text)
    if not match:
        return text

    content = match.group(2).strip()
    return f"参考答案：{content}"


def split_into_blocks(paragraphs: List[str]) -> List[List[str]]:
    """
    按题号切分题目块。

    规则：
    - 遇到“数字 + 点/顿号/句点”开头时，视为新题开始
    - 下一道题出现前的所有行，都属于当前题
    """
    blocks: List[List[str]] = []
    current_block: List[str] = []

    for paragraph in paragraphs:
        question_number = parse_question_number(paragraph)

        if question_number is not None:
            if current_block:
                blocks.append(current_block)
            current_block = [paragraph]
        else:
            if current_block:
                current_block.append(paragraph)

    if current_block:
        blocks.append(current_block)

    return blocks


def build_question_record(block: List[str]) -> Optional[Dict[str, str]]:
    """
    将单个题块转换为数据库记录。

    question_text:
    - 保留题干和选项

    answer_text:
    - 保留参考答案、答案解析等
    """
    if not block:
        return None

    question_lines: List[str] = []
    answer_lines: List[str] = []
    in_answer_section = False

    for line in block:
        line = clean_line(line)
        if not line:
            continue

        if is_answer_line(line):
            in_answer_section = True
            answer_lines.append(normalize_answer_line(line))
            continue

        if in_answer_section:
            answer_lines.append(line)
            continue

        if looks_like_option_line(line):
            question_lines.append(normalize_option_line(line))
        else:
            question_lines.append(line)

    question_text = "\n".join(question_lines).strip()
    answer_text = "\n".join(answer_lines).strip()

    if not question_text:
        return None

    return {
        "question_text": question_text,
        "answer_text": answer_text,
    }


def parse_questions(paragraphs: List[str]) -> List[Dict[str, str]]:
    """
    将 Word 段落解析为题目列表。
    """
    blocks = split_into_blocks(paragraphs)
    questions: List[Dict[str, str]] = []

    for block in blocks:
        record = build_question_record(block)
        if record:
            questions.append(record)

    if not questions:
        raise ValueError("没有解析到任何题目，请检查文档是否按题号开头。")

    return questions


def initialize_database(db_path: Path) -> None:
    """
    初始化 SQLite 数据库。

    表结构固定为：
    - id: 主键自增
    - question_text: 题目正文
    - answer_text: 答案和解析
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

    说明：
    - 这里默认是追加导入，不会清空旧数据。
    - 这样适合你后面把不同格式的题库分批导入同一个数据库。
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
    1. 提取文本
    2. 解析题目
    3. 初始化数据库
    4. 追加写入数据库
    """
    try:
        paragraphs = extract_paragraph_texts(DOCX_PATH)
        questions = parse_questions(paragraphs)
        initialize_database(DB_PATH)
        inserted_count = save_questions_to_database(DB_PATH, questions)

        print(f"处理完成，共解析 {len(questions)} 道题。")
        print(f"成功写入数据库记录数：{inserted_count}")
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
