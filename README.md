# Cherry Studio 费用仪表盘 (Cherry Studio Cost Dashboard)

本地 AI 花费 & Token 可视化仪表盘 —— 读取 Cherry Studio 的本地数据库，生成美观的交互式 HTML 图表。**纯本地运行，数据不上传，零第三方依赖。**

> 实时监控你在 Cherry Studio 里所有模型（DeepSeek / OpenAI / 通义千问 / Kimi / 智谱 / 本地 Ollama …）的真实花费。

![demo](docs/demo.png)

## 特性

- 💰 今日 / 本月 / 累计花费与 Token 一目了然
- 📊 多图表：每日花费趋势、厂商占比、模型使用排行、峰谷小时分析
- 🕒 峰谷小时分析：找出一天中花钱最多的时段（按 ¥/百万 token 有效单价）
- 🔄 实时模式：内置本地服务器 + 页面内一键刷新
- 🌙 暗黑模式、移动端自适应
- 🔒 纯本地：数据来自本机数据库，不联网、不上传；仅用 Python 标准库，零安装依赖

## 快速开始

需要 Python 3.10+。

1. 下载本仓库（或只下载 `ai_cost_tracker.py` 和 `chartjs.min.js` 两个文件）
2. 在目录里运行：

   ```bash
   python ai_cost_tracker.py --serve
   ```

3. 浏览器自动打开 `http://127.0.0.1:8765` 查看仪表盘

也可以只生成静态 HTML：

```bash
python ai_cost_tracker.py
```

生成到当前目录的 `ai-cost-dashboard/dashboard.html`，双击即可打开。

## 命令行参数

| 参数 | 说明 |
|------|------|
| `--serve` | 启动实时模式（内置服务器 + 自动打开浏览器） |
| `--db <path>` | 指定 Cherry Studio 数据库路径（默认自动探测） |
| `--out <dir>` | 指定输出目录（默认 `./ai-cost-dashboard`） |
| `--port <n>` | 实时模式端口（默认 8765，被占用自动顺延） |
| `--rate <n>` | 美元→人民币汇率（默认 7.2，仅供参考） |

## 数据来源

- 读取 Cherry Studio 本地数据库 `cherrystudio.sqlite` 的 `ai_usage_record` 表
- 自动探测位置：
  - Windows：`%APPDATA%\CherryStudio\Data\cherrystudio.sqlite`
  - macOS：`~/Library/Application Support/CherryStudio/Data/cherrystudio.sqlite`
  - Linux：`~/.config/CherryStudio/Data/cherrystudio.sqlite`
- 找不到时用 `--db` 手动指定

## 隐私声明

- 所有数据均在本地处理，**不会上传到任何服务器**
- README 截图中的金额为演示假数据（`docs/demo.png`）

## 常见问题

- **端口被占用？** 脚本会自动向后顺延端口，或用 `--port` 手动指定。
- **图表不显示？** 确认 `chartjs.min.js` 与脚本在同一目录（脚本也会自动把它复制到输出目录）。
- **重复双击启动？** 脚本会自动清理旧实例，保证单实例运行。

## 许可证

MIT License

---

本项目由 AI 辅助开发。有问题欢迎提交 Issue。
