# Git 基础

## 常用流程

```bash
git status                 # 查看改动
git add .                  # 暂存全部改动
git commit -m "说明"       # 提交
git push                   # 推送到远程
```

## 分支

| 命令 | 作用 |
| --- | --- |
| `git branch` | 查看分支 |
| `git switch -c feature/x` | 新建并切换分支 |
| `git merge feature/x` | 合并分支 |
