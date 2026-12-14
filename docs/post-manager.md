# 本地文章管理与内容工作台

在项目根目录双击 `manage-posts.cmd`，浏览器会打开本地工作台。保持启动窗口开启；关闭窗口或按 `Ctrl+C` 即可停止。

仅依赖 Python 3.11+ 标准库（本机为 Python 3.12，无需额外安装依赖）。也可以在项目根目录运行：

```shell
python tools/post_manager/server.py
```

默认地址为 `http://127.0.0.1:8765/`；若端口被占用，会自动选择空闲端口并在终端输出。

## 核心功能

1. **一键新建随笔**：点击顶部「新建随笔」，填写日期（默认今天）、标题（留空自动生成 `MM.DD`）、简介、标签、可选网易云歌曲链接以及可选 `location` / `mood` / `weather`，自动创建 `content/posts/YYYY-MM-DD/index.md`（若日期目录已存在会安全拒绝，不会覆盖），之后直接用 Typora 打开写正文、插照片即可。
2. **前台默认风格切换**：在顶部工作台可直接切换博客默认视觉风格——**纸感随笔（`journal`）**、**清透玻璃（`glass`）**、**极简刊物（`zine`）**，改动会保格式写入 `hugo.toml` 的 `defaultStyle`；同时博客前台顶部导航也内置了实时切换开关。
3. **文章批量管理与缩略图列表**：支持按标题、日期范围、标签、发布状态（已发布 / 已隐藏 / 待发布 / 已过期）筛选，列表展示封面缩略图、字数、体检状态与全部单曲；支持批量显示/隐藏、置顶/取消置顶、自定义排序值（`weight`）、增删标签。所有修改均先弹出预览确认再原子写入。
4. **文章健康体检**：自动扫描每篇随笔，提示同目录重复图片（SHA256）、缺失封面、本地图片裂图、大小写不匹配（Linux 部署隐患）以及缺失摘要。
5. **重复歌曲统计**：按网易云歌曲 ID 聚合全部随笔中的歌曲（支持单篇多首歌），纯本地解析无需联网。
6. **Git 一键发布与撤销备份**：顶部点击「Git 发布」可查看当前分支和变更文件，填写提交说明（留空自动生成）即可执行 `git add -A`、`git commit` 并推送至远程；也可以直接双击根目录的 `publish-blog.cmd` 一键提交推送。批量字段修改均在 `.post-manager/batches/` 保留原文备份并支持撤销。

## 模块结构

```text
tools/post_manager/
├── server.py        # 本机 HTTP 服务、Host/Origin/Token 安全校验、缩略图接口
├── store.py         # 文章管理主入口、批量事务与撤销、新建日记
├── frontmatter.py   # TOML 保格式/保注释/保 BOM 与换行符编辑
├── songs.py         # 多歌曲 shortcode 解析
├── health.py        # 封面/图片/大小写/重复文件/摘要健康体检
├── git_ops.py       # 本机 Git 状态检查、提交与安全推送
├── site_config.py   # 保格式读写 hugo.toml 的 defaultStyle
├── file_ops.py      # 原子写入与符号链接/联接点安全防护
└── web/             # 零依赖前端界面（index.html / app.js / styles.css）
```

## 验证命令

```shell
python -m unittest discover -s tools/post_manager -p "test_*.py" -v
```
