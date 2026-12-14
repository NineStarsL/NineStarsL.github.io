# 每日音乐卡片与「歌单」页

在文章中插入网易云音乐链接即可自动渲染为黑胶封套质感卡片，并自动收录到站点的 **「歌单」(`/songs/`)** 页面与首页卡片标签中：

```text
{{< song url="https://music.163.com/#/song?id=2601622789" >}}
```

还可以附带一句 `note`，记录今天选这首歌的理由：

```text
{{< song
    url="https://music.163.com/#/song?id=2601622789"
    note="新加坡雨夜单曲循环"
>}}
```

## 手动覆盖与本地封面

旧写法继续 100% 兼容。如果提供了本地 `cover`（如 `song-cover.jpg`），Hugo 构建时会自动将其裁剪压缩为 `240×240` WebP 缩略图，避免下载数 MB 原图：

```text
{{< song
    title="空心"
    artist="光泽"
    cover="song-cover.jpg"
    url="https://music.163.com/#/song?id=435288399"
>}}
```

## 多图拼贴（可选）

原有 `<div class="image-row">` 写法继续完全兼容，且构建时会自动升级为 WebP 响应式图 + 点击放大灯箱。新文章也可以使用更简洁的 `gallery` 短代码：

```text
{{< gallery cols="2" images="1.jpg, 2.jpg" >}}
```

## 联网与缓存

- 自动获取歌名、歌手和封面使用 Hugo 原生 `resources.GetRemote` 并写入文件缓存；GitHub Actions 已启用 `/tmp/hugo_cache` 跨构建缓存，减少重复联网并提升部署速度。
- 网络不可用时会自动降级为默认占位，不阻塞页面生成。如需强制刷新缓存，可执行 `hugo server --ignoreCache`。
