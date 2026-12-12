## Windows 10 / 11 启动修复

- 首次使用默认显示主窗口。已保存的托盘启动设置会保留。若双击后看不到窗口，请先从托盘退出旧实例，再在下载目录运行 `SonicInput-v0.8.9-win64.exe --show`。可在设置里取消“启动后最小化到托盘”。
- 托盘无法显示时，程序会打开主窗口，关闭窗口即可退出。
- GUI 初始化异常会弹出错误提示。需要反馈问题时，可查看 `%APPDATA%\SonicInput\logs\crash.log`，分享前请隐去个人信息。
- 发布检查会在全新配置下无参数启动打包后的程序，确认 Qt 事件循环运行且主窗口可见。

## Windows startup fixes

New profiles open the main window by default. Existing tray preferences are preserved. Use `SonicInput-v0.8.9-win64.exe --show` to show the window for one launch. If the tray is unavailable, the window opens automatically and closing it exits the app. GUI initialization exceptions now display a diagnostic message and log path.

Download the Windows x64 executable below. The accompanying SHA-256 file can be used to verify the download.

Related reports: #4 and #5.
