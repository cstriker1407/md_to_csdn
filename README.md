# md_to_csdn

自动将本地 Markdown 文章批量发布到 [CSDN 博客](https://www.csdn.net/)，通过 Playwright CDP 控制已登录的 Chrome 浏览器完成表单填写和内容粘贴，无需 CSDN API。

---

## 功能特性

- 通过剪贴板粘贴方式上传图片（稳定，无需抓取上传接口）
- 自动填写摘要、封面图、文章类型、创作声明
- 支持批量处理，进度自动保存，中断后可续跑
- 内置防风控延迟（随机间隔 + 定期长休息）
- 支持草稿模式和直接发布模式

---

## 目录结构约定

每篇文章对应一个目录，目录下包含以下文件：

```
posts/
└── YYYY/
    └── MM/
        └── article-slug/
            ├── title.md          # 文章标题（一行纯文本）
            ├── abstract.md       # 摘要（2-3 句纯文本）
            ├── cover.png         # 封面图（词云或其他图片）
            ├── cover_keywords.md # 第一行=封面标题，后续行=关键词
            ├── content_01.md     # 正文第一段（Markdown）
            ├── content_02.png    # 正文图片
            ├── content_03.md     # 正文第二段
            └── ...               # 以此类推，按文件名排序
```

> **content_XX 序列**是核心：脚本按文件名顺序依次粘贴，`.md` 文件粘贴为文本，`.png/.jpg` 文件粘贴为图片（CSDN 自动上传到 CDN）。

---

## 安装

### 1. 安装依赖

```bash
pip install -r requirements.txt
playwright install chromium
```

### 2. 安装字体（封面生成用，可选）

封面生成脚本 `gen_covers.py` 需要中文字体，默认使用 `C:/Windows/Fonts/simhei.ttf`，可在脚本内修改路径。

---

## 使用方法

### 第一步：启动 Chrome 调试模式

**Windows：**
```cmd
"C:\Program Files\Google\Chrome\Application\chrome.exe" --remote-debugging-port=9222 --user-data-dir="C:\temp\chrome_csdn"
```

**macOS：**
```bash
/Applications/Google\ Chrome.app/Contents/MacOS/Google\ Chrome --remote-debugging-port=9222 --user-data-dir=/tmp/chrome_csdn
```

在打开的 Chrome 窗口中**手动登录 CSDN**，然后进行下一步。

### 第二步：（可选）生成封面图

```bash
python gen_covers.py --posts-dir ./posts
```

脚本会扫描所有含 `cover_keywords.md` 的目录，生成词云封面 `cover.png`。

### 第三步：运行发布脚本

**批量发布（草稿模式，推荐）：**
```bash
python csdn_publisher.py ./posts
```

**批量直接发布：**
```bash
python csdn_publisher.py ./posts --publish
```

**发布单篇（调试用）：**
```bash
python csdn_publisher.py ./posts --one 2019/07/my-article
```

**干跑（填表但不点发布）：**
```bash
python csdn_publisher.py ./posts --dry-run
```

**限制篇数：**
```bash
python csdn_publisher.py ./posts --limit 10
```

---

## 命令行参数

| 参数 | 说明 |
|------|------|
| `posts_dir` | 文章根目录（必填） |
| `--one REL_PATH` | 只发布单篇，相对路径如 `2019/07/slug` |
| `--publish` | 直接发布（默认：保存为草稿） |
| `--dry-run` | 填写表单但不点击发布/保存 |
| `--limit N` | 本次最多处理 N 篇 |
| `--break-every N` | 每 N 篇额外休息一次（默认 10） |
| `--cdp URL` | Chrome CDP 地址（默认 `http://localhost:9222`） |
| `--verbose` | 输出 DEBUG 级别日志 |

---

## 进度记录

脚本在同目录下自动维护 `csdn_progress.json`：

```json
{
  "done": [
    "2019\\07\\my-article",
    "2019\\08\\another-article"
  ]
}
```

中断后重新运行同样命令，已完成的文章会自动跳过。

---

## 发布流程说明

每篇文章的自动化流程：

1. 新建标签页，打开 CSDN 编辑器
2. 填写标题
3. 按顺序粘贴 `content_XX` 文件（图片用剪贴板，文字用剪贴板）
4. 打开发布对话框，填写摘要、封面、文章类型、创作声明
5. 保存为草稿（若 `--publish` 则继续点击发布）
6. 关闭标签页，等待随机间隔后处理下一篇

### 防风控策略

- 每篇间隔：随机 18–40 秒
- 每 10 篇：额外休息 90–150 秒
- 每 50 篇：额外休息 300–480 秒

---

## 注意事项

1. **图片上传依赖剪贴板**：脚本通过 PowerShell 将图片写入 Windows 剪贴板，再 Ctrl+V 粘贴到编辑器。长时间运行后可能因剪贴板占用导致上传失败，重启 Chrome 后可恢复。

2. **CSDN 每日发布限额**：直接发布有每日上限，建议先全部存为草稿，再分批手动发布。

3. **仅支持 Windows**：剪贴板操作依赖 PowerShell + `System.Windows.Forms`，macOS/Linux 需要修改 `_clipboard_set_image` 和 `paste_text_to_editor` 函数。

4. **需要已登录的 Chrome**：脚本不处理登录流程，需要手动在调试 Chrome 中完成登录。

---

## 与 wp_to_md 配合使用

本工具是 [wp_to_md](https://github.com/cstriker1407/wp_to_md) 的下游工具：

```
WordPress 备份 (.xml)
      ↓  wp_to_md
本地 Markdown 文章目录（YYYY/MM/slug/）
      ↓  md_to_csdn（本工具）
CSDN 草稿箱
```

---

## License

MIT
