# my-wiki

基于 [MkDocs Material](https://squidfunk.github.io/mkdocs-material/) 的个人知识库，纯 Markdown + Git 管理。

> 仓库已公开，线上站点：<https://zenithjourney.github.io/my-wiki/>（推送 `main` 后由 GitHub Actions 自动构建发布）。

## 与 Obsidian 的关系

本仓库是**独立的 Git 知识库**，与本地 Obsidian 库（`C:\Users\L\Documents\Obsidian知识库`）**内容互不相通**：不自动同步、不互相读写、不再从 Obsidian 导入笔记。目录命名沿用 Obsidian 的体系只是历史原因，两者各自演进。

## 日常写作流程（纯 Git）

```bash
# 1. 拉取最新内容
git pull

# 2. 在 docs/ 对应目录新建或修改 .md（用任意编辑器，如 VS Code）

# 3. 本地预览（可选，改完自动刷新）
.venv\Scripts\python -m mkdocs serve   # 打开 http://127.0.0.1:8000/my-wiki/

# 4. 提交并推送到 GitHub
git add .
git commit -m "docs: 说明这次改了什么"
git push
```

## 目录结构

```
my-wiki/
├── mkdocs.yml                站点配置（主题、导航 nav、插件）
├── requirements.txt          构建依赖（mkdocs-material、jieba）
├── docs/
│   ├── index.md              首页
│   ├── 00_Inbox/             灵感收集：原始素材、口述转文字、待审卡片
│   ├── 01_Projects/          进行中的项目
│   ├── 02_Areas/             长期领域、知识卡
│   ├── 03_Resources/         参考资料、学习笔记
│   ├── 04_Archive/           归档
│   ├── 05_Skills/            技能与流程（含本地预览指南）
│   ├── 06_Wiki/              知识库自身（索引、规则、关于）
│   └── 07_Diary/             日记（文件名 YYYY-MM-DD.md）
├── .github/workflows/deploy.yml
└── README.md
```

## 新增页面

1. 在 `docs/` 下对应目录创建 `.md` 文件，一级标题写页面名；
2. 在 `mkdocs.yml` 的 `nav` 中登记该文件路径；
3. 运行 `.venv\Scripts\python -m mkdocs build --strict` 验证无断链、无漏登记；
4. `git add / commit / push`。

## 换电脑使用

在新电脑上登录一次 GitHub 账号 `ZenithJourney`，然后：

```bash
git clone https://github.com/ZenithJourney/my-wiki.git
cd my-wiki
python -m venv .venv && .venv\Scripts\activate
pip install -r requirements.txt
mkdocs serve
```
