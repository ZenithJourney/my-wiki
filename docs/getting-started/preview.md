# 本地预览与发布

## 本地预览

```bash
python -m venv .venv && source .venv/bin/activate
pip install -r requirements.txt
mkdocs serve        # 打开 http://127.0.0.1:8000
```

Windows PowerShell 激活虚拟环境：

```powershell
.venv\Scripts\Activate.ps1
```

## 发布到 GitHub Pages

1. 把仓库推送到 GitHub 的 `main` 分支；
2. 仓库 **Settings → Pages → Build and deployment → Source** 选择 **GitHub Actions**；
3. 等待 Actions 中的 `Deploy MkDocs to Pages` 完成，访问 `https://<用户名>.github.io/my-wiki/`。

!!! tip "提示"
    新增页面后，记得在 `mkdocs.yml` 的 `nav` 中登记，否则 `--strict` 构建会报错。
