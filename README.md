# my-wiki

基于 [MkDocs Material](https://squidfunk.github.io/mkdocs-material/) + GitHub Pages 的个人知识库。

在线访问：<https://zenithjourney.github.io/my-wiki/>

## 本地预览

```bash
python -m venv .venv
source .venv/bin/activate      # Windows PowerShell: .venv\Scripts\Activate.ps1
pip install -r requirements.txt
mkdocs serve
```

## 目录结构

```
mkdocs.yml                    站点配置（主题、导航、插件）
requirements.txt              构建依赖
docs/                         知识库正文（Markdown）
.github/workflows/deploy.yml  推送到 main 后自动构建并发布到 GitHub Pages
```

新增页面：在 `docs/` 下创建 `.md`，并在 `mkdocs.yml` 的 `nav` 中登记。
