# 拍照搜题后端 API

基于 **FastAPI** + **百度 OCR** + **Whoosh 全文索引** 的题库搜索后端，配套 Flutter 前端 [xfjf-frontend](https://github.com/KevinllBin/xfjf-frontend)。

---

## 功能概述

1. 接收前端上传的图片（文件流或 Base64）
2. 调用百度通用文字识别 OCR 提取题目文本
3. 使用 jieba 分词 + Whoosh 全文检索召回候选题目
4. 通过 `difflib.SequenceMatcher` 二次重排，返回匹配度最高的前 3 道题及答案

---

## 配套前端

| 仓库 | 说明 |
|------|------|
| [KevinllBin/xfjf-frontend](https://github.com/KevinllBin/xfjf-frontend) | Flutter 拍照搜题前端（Android / iOS） |

前端通过 `POST /upload` 接口上传图片，并展示 OCR 识别文本和搜题结果。

---

## 目录结构

```
.
├── main.py                         # FastAPI 入口，定义 /upload 接口
├── question_search.py              # 题库搜索引擎（Whoosh + jieba）
├── import_numbered_question_bank.py # 从 Word 自动编号文档导入题库
├── preprocess_question_bank.py     # 题库预处理工具
├── question_bank.db                # SQLite 题库数据库
├── question_index/                 # Whoosh 全文索引目录（自动生成）
├── requirements.txt                # Python 依赖
└── test.py                         # 测试脚本
```

---

## 环境要求

- Python 3.10+
- 百度智能云账号（用于 OCR）

---

## 快速开始

### 1. 安装依赖

```bash
pip install -r requirements.txt
```

### 2. 配置百度 OCR 密钥

在 [百度智能云控制台](https://console.bce.baidu.com/) 创建应用，获取 `API Key` 和 `Secret Key`，然后设置环境变量：

```bash
export BAIDU_OCR_API_KEY="your_api_key"
export BAIDU_OCR_SECRET_KEY="your_secret_key"
```

### 3. 准备题库

题库数据存放于 `question_bank.db`（SQLite），表结构如下：

```sql
CREATE TABLE questions (
    id            INTEGER PRIMARY KEY AUTOINCREMENT,
    question_text TEXT NOT NULL,
    answer_text   TEXT
);
```

如需从 Word 自动编号文档导入题目，将文档命名为 `选择.docx` 放在项目根目录，然后执行：

```bash
pip install python-docx
python import_numbered_question_bank.py
```

### 4. 启动服务

```bash
python main.py
```

服务默认监听 `http://0.0.0.0:8000`。

可通过环境变量自定义：

| 变量 | 默认值 | 说明 |
|------|--------|------|
| `HOST` | `0.0.0.0` | 监听地址 |
| `PORT` | `8000` | 监听端口 |
| `RELOAD` | `false` | 是否开启热重载（开发模式） |
| `CORS_ALLOW_ORIGINS` | `*` | 允许的跨域来源，多个用逗号分隔 |

---

## API 接口

### `GET /`

健康检查。

**响应示例**

```json
{ "message": "Question OCR Search API is running." }
```

---

### `POST /upload`

上传图片，自动 OCR 识别后搜题，返回最匹配的前 3 道题目。

**请求方式**：`multipart/form-data`

| 字段 | 类型 | 说明 |
|------|------|------|
| `file` | File | 图片文件（与 `image_base64` 二选一） |
| `image_base64` | string | Base64 编码图片（与 `file` 二选一，支持 `data:image/...` 前缀） |

> 图片超过 4 MB 时会自动压缩后再提交百度 OCR。

**响应示例**

```json
{
  "ocr_text": "林某驾车以110公里小时的速度在城市道路行驶...",
  "count": 3,
  "results": [
    {
      "id": 123,
      "score": 0.9132,
      "question_text": "林某驾车以110公里/小时的速度在城市道路行驶，...\nA:醉酒驾驶\nB:超速驾驶\nC:疲劳驾驶\nD:肇事逃逸",
      "answer_text": "参考答案：ABD",
      "question_similarity": 0.8954,
      "whoosh_score": 12.3456
    }
  ]
}
```

---

## 题库索引说明

`QuestionSearchEngine` 会在首次搜索时自动构建 Whoosh 索引（保存于 `question_index/`）。

如需手动重建索引（例如题库更新后），执行：

```bash
python question_search.py
```

---

## 开发说明

### 跨域配置

默认允许所有来源（`*`）。生产环境建议通过 `CORS_ALLOW_ORIGINS` 环境变量指定具体域名：

```bash
export CORS_ALLOW_ORIGINS="https://your-frontend.example.com"
```

### 热重载（开发模式）

```bash
RELOAD=true python main.py
```

---

## 相关链接

- 前端仓库：[KevinllBin/xfjf-frontend](https://github.com/KevinllBin/xfjf-frontend)
- 百度 OCR 文档：[https://ai.baidu.com/ai-doc/OCR/](https://ai.baidu.com/ai-doc/OCR/)
- FastAPI 文档：[https://fastapi.tiangolo.com/](https://fastapi.tiangolo.com/)
