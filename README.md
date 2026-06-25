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

## 完整工作流

```
index_optimize.md          # wp_to_md 输出的 Markdown 正文
      ↓  split_post.py
content_01.md / content_02.png / content_03.md ...   # 按段拆分
      ↓  gen_covers.py
cover.png                  # 封面图
      ↓  csdn_publisher.py
CSDN 草稿箱
```

---

## 目录结构约定

每篇文章对应一个目录，脚本运行前需满足以下结构：

```
posts/
└── YYYY/
    └── MM/
        └── article-slug/
            ├── title.md          # 文章标题（一行纯文本）
            ├── abstract.md       # 摘要（2-3 句纯文本）
            ├── index_optimize.md # 文章正文（split_post.py 的输入）
            ├── cover_keywords.md # 关键词，每行一个（gen_covers.py 的输入）
            ├── cover.png         # 封面图（gen_covers.py 生成）
            ├── content_01.md     # 正文第一段（split_post.py 生成）
            ├── content_02.png    # 正文图片（split_post.py 提取）
            └── content_03.md     # 正文第二段（split_post.py 生成）
```

> **content_XX 序列**是 `csdn_publisher.py` 的核心输入：脚本按文件名顺序依次粘贴，`.md` 文件粘贴为文本，`.png/.jpg` 等图片文件粘贴后等待 CSDN 自动上传到 CDN。

---

## 安装

### 1. 安装依赖

```bash
pip install -r requirements.txt
playwright install chromium
```

### 2. 安装字体（封面生成用，可选）

`gen_covers.py` 需要中文字体，默认优先使用 `C:/Windows/Fonts/msyh.ttc`（微软雅黑），可在脚本内的 `FONT_CANDIDATES` 列表修改。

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

### 第二步：拆分正文为 content_XX 序列

```bash
python split_post.py ./posts
```

读取每篇文章的 `index_optimize.md`，将本地图片引用提取为独立的 `content_XX.png` 文件，文字段落写成 `content_XX.md` 文件。已拆分过的目录自动跳过。

```bash
# 强制重新拆分（覆盖已有 content_XX 文件）
python split_post.py ./posts --force

# 调试单篇
python split_post.py ./posts --one 2019/07/my-article
```

### 第三步：生成封面图

```bash
python gen_covers.py ./posts --site "你的博客名"
```

扫描所有含 `cover_keywords.md` 的目录，生成词云封面 `cover.png`，已有封面的目录自动跳过。

### 第四步：运行发布脚本

```bash
# 批量发布（草稿模式，推荐）
python csdn_publisher.py ./posts

# 批量直接发布
python csdn_publisher.py ./posts --publish

# 调试单篇
python csdn_publisher.py ./posts --one 2019/07/my-article

# 干跑（填表但不点发布/保存）
python csdn_publisher.py ./posts --dry-run

# 限制篇数
python csdn_publisher.py ./posts --limit 10
```

---

## 命令行参数

### split_post.py

| 参数 | 说明 |
|------|------|
| `posts_dir` | 文章根目录（必填） |
| `--one REL_PATH` | 只处理单篇，相对路径如 `2019/07/slug` |
| `--force` | 覆盖已有 content_XX 文件 |
| `--verbose` / `-v` | 输出 DEBUG 级别日志 |

### gen_covers.py

| 参数 | 说明 |
|------|------|
| `posts_dir` | 文章根目录（必填） |
| `--site NAME` | 封面左下角水印文字（如博客名） |
| `--force` | 覆盖已有 cover.png |
| `--one DIR` | 只处理单个目录 |
| `--size WxH` | 图片尺寸（默认 `1200x628`） |

### csdn_publisher.py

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

`csdn_publisher.py` 在同目录下自动维护 `csdn_progress.json`：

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

## 注意事项

1. **标签和分类专栏会尝试自动设置**：分类专栏从 `category.md` 读取，标签从 `cover_keywords.md` 的关键词搜索匹配。两者均做了容错处理，匹配失败时打 warning 继续，不会中断发布流程。发布后可在草稿管理页确认结果。

2. **图片上传依赖剪贴板**：脚本通过 PowerShell 将图片写入 Windows 剪贴板，再 Ctrl+V 粘贴到编辑器。长时间运行后可能因剪贴板占用导致上传失败，重启 Chrome 后可恢复。

3. **仅支持 Windows**：剪贴板操作依赖 PowerShell + `System.Windows.Forms`，macOS/Linux 需要修改 `_clipboard_set_image` 和 `paste_text_to_editor` 函数。

4. **CSDN 每日发布限额**：直接发布有每日上限，建议先全部存为草稿，再分批手动发布。

5. **需要已登录的 Chrome**：脚本不处理登录流程，需要手动在调试 Chrome 中完成登录。

---

## 与 wp_to_md 配合使用

本工具是 [wp_to_md](https://github.com/cstriker1407/wp_to_md) 的下游工具：

```
WordPress 备份 (.wpress)
      ↓  wp_to_md
index_optimize.md（本地 Markdown）
      ↓  md_to_csdn（本工具）
CSDN 草稿箱
```

---

## License

MIT
