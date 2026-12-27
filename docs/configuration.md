# 配置

| 配置 | 默认值 | 说明 |
|---|---|---|
| `JWEAVER_HOME` / `--home` | `~/.jweaver` | 数据根目录 |
| `JWEAVER_PORT` / `--port` | `9821` | Chrome 调试端口 |
| `JWEAVER_USER_DATA_DIR` | `~/.jweaver/chrome-profile` | 独立登录态目录 |
| `JWEAVER_CHROME_APP` | `/Applications/Google Chrome.app` | Chrome.app 路径 |
| `~/.jweaver/config.toml` | 无 | 可写 `port`、`user_data_dir`、`chrome_app` |
| 录制输出 | `~/.jweaver/recordings/<session>/` | 证据链 |
| 生成脚本 | `<session>/generated_script.py` | `generate` 的默认输出 |

查看最终生效的配置：

```bash
uv run jw config
```

注意：

- Chrome 136+ 禁止对默认 user-data-dir 开远程调试，所以 jweaver 只用独立目录；指向日常 Chrome 目录会被拒绝。
- 如果 `jw status` 返回 `foreign_browser: true`，说明 `9821` 被另一台 Chrome 占用。jweaver 不会接管它，请换端口或先退出那台浏览器。
- 调试端口只监听 `127.0.0.1`，不要把它转发到公网。