# 写第一篇笔记

在 `docs/` 下对应目录新建一个 `.md` 文件，例如 `docs/03_Resources/docker-basics.md`：

```markdown
# Docker 基础

## 常用命令

- `docker ps` 查看运行中的容器
- `docker images` 查看本地镜像
```

然后把它加进 `mkdocs.yml` 的 `nav`（`03_Resources` 分组下）：

```yaml
nav:
  - 03_Resources · 参考资料:
      - 目录说明: 03_Resources/index.md
      - Docker 基础: 03_Resources/docker-basics.md
```

保存后本地预览会自动刷新。
