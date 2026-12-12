## v0.8.10 性能更新

- 启动时按需加载可选服务和词典，主窗口改用轻量 Qt 样式。保留主题色设置和 Fluent 设置界面。
- 分块转写不再重复排队。结果就绪后直接唤醒等待线程，已完成的即时分块释放原始音频。
- 本地词库先检索候选再评分，减少中文近音检索耗时和英文索引内存。
- Windows 单文件版首次运行会在用户缓存目录保留解包文件，以便后续复用。每个版本单独缓存，旧版退出后可清理对应缓存。构建脚本默认最多使用四个逻辑核心。
- 保留 v0.8.9 的启动修复。旧配置如设置了最小化启动，可运行 `SonicInput-v0.8.10-win64.exe --show` 打开窗口。

## Performance update

- Load optional providers and pronunciation data on demand. Use lightweight styling for the main window.
- Submit audio chunks once, wake on completion and release processed audio. Index lexicon candidates before scoring them.
- The Windows executable caches extracted runtime files per version for faster repeat launches. You can remove an old version’s cache after exiting it.
- Use `SonicInput-v0.8.10-win64.exe --show` to override a saved tray preference for one launch.

The download includes a SHA-256 checksum. Local speech models are separate.
