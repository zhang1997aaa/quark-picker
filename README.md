# QuarkPicker

夸克网盘分享的**选择性下载**工具：粘贴分享链接 → 解析出文件列表 → 勾选你真正要的那个版本 → 推送到 aria2。

专治一种具体痛点：**一个资源放了多个清晰度（REMUX / 1080p / x265 等），工具却把全部都拉下来。**

![布局示意](https://img.shields.io/badge/UI-单页应用-4f8cff) ![python](https://img.shields.io/badge/python-3.13-3776ab) ![license](https://img.shields.io/badge/license-MIT-green)

---

## 特性

- **勾选式下载** —— 解析出文件清单，你自己挑，不做「全量自动」
- **按清晰度自动勾选** —— 同目录多版本只留一个，三档策略：最高画质 / 体积最大 / 体积最小
- **剧集保护** —— 识别 `S01E01`、`第01集`、`EP01` 这类集数标记，多集不会被误合并成一集
- **页面内配置** —— Cookie、aria2 参数都在网页里改，无需改代码
- **双向校验** —— Cookie 有效性（含会员类型、空间用量）和 aria2 连接都能一键测
- **子文件夹** —— 可以把这次下载丢进 aria2 下载目录下的指定子目录
- **可选清理** —— 推送成功后自动把云端网盘副本移入回收站，省配额
- **自动展开目录** —— 分享是文件夹时递归展开成文件列表，不用一层层点

## 效果

![界面截图](docs/screenshot.jpg)

上图是一个分享里塞了 **11 个版本**（不同 HDR、音轨、字幕轨）的情况。解析后每个文件都标出「11 个版本」，
点一下「智能勾选」，只勾中画质最好的那个 82.13 GB 的 UHD REMUX，其余 10 个全部落空。

## 界面布局

```
┌──────────────────────────────────────────────────────────────┐
│  QuarkPicker      [下载] [设置]                              │
├──────────────────────────────────────────────────────────────┤
│  [ https://pan.quark.cn/s/xxxxxxx                  ] [解析]  │
├──────────────────────────────────────────────────────────────┤
│  ☑  电影名(2024)/xxx.2160p.REMUX.mkv          36.26 GB       │
│  ☐  电影名(2024)/xxx.1080p.x265.mkv            6.05 GB  [3 个版本 · 推荐]
│  ☐  电影名(2024)/xxx.1080p.WEB-DL.mkv          8.10 GB       │
│                                                              │
│  [智能勾选] [最高画质▾] [清空]      已选 1 项 · 合计 36.26 GB │
│                                                              │
│  转存目录   [ /来自：分享                        ]           │
│  子文件夹   [ 留空 = 直接下到 aria2 根目录      ] [推送到 aria2]│
└──────────────────────────────────────────────────────────────┘
```

## 工作流程

```
浏览器 → QuarkPicker(Flask) → 夸克分享 API → 转存到你的网盘
                                    ↓
                            取直链(带 Set-Cookie)
                                    ↓
                            aria2 JSON-RPC → 落到 NAS/服务器磁盘
```

> **为什么必须转存？** 夸克的 `/1/clouddrive/file/download` 只接受**自己网盘**的 `fid`，分享里的文件拿不到直链。所以中间一定有一次转存动作。这也是为什么会有「转存目录」这个设置。

---

## 部署

### 方式一：Docker Compose（推荐）

```bash
git clone https://github.com/zhang1997aaa/quark-picker.git
cd quark-picker
docker compose up -d --build
```

启动后访问 `http://<你的IP>:5010`。

`docker-compose.yml` 已经把配置目录挂载出来了，容器重建不会丢配置：

```yaml
services:
  quark-picker:
    build: .
    image: quark-picker:local
    container_name: quark-picker
    ports:
      - "5010:5010"
    restart: unless-stopped
    volumes:
      - /your/path/quark-picker/data:/data
    environment:
      PORT: "5010"
      CONFIG_PATH: "/data/config.json"
```

首次启动会在 `/data/config.json` 自动生成默认配置，之后所有设置都在网页里改。

### 方式二：Docker Run

```bash
docker build -t quark-picker:local .
docker run -d --name quark-picker \
  -p 5010:5010 \
  -v /your/path/quark-picker/data:/data \
  --restart unless-stopped \
  quark-picker:local
```

### 方式三：本地直接跑（适合调试）

```bash
pip install flask requests
python app.py
```

Windows 双击 `start.bat` 即可。

配置路径会自动适配：有 `/data` 目录时用 `/data/config.json`，否则落到项目下的 `data/config.json`。

---

## 配置

所有配置都在网页的「设置」页里改，保存即生效。

### 1. 夸克 Cookie

1. 浏览器打开 <https://pan.quark.cn> 并登录
2. 按 `F12` 打开开发者工具 → `Network`（网络）
3. 刷新页面，点任意一个发往 `quark.cn` 的请求
4. 在 `Request Headers` 里找到 `cookie:`，**只复制冒号后面的值**

> ⚠️ **最常见的坑**：不要带 `Cookie: ` 这个前缀。带上之后夸克接口会返回
> `500 inner error` 而不是正常的 `401`，非常难排查。本工具会自动剥掉这个前缀，
> 但你自己检查配置时也要留意。

> Cookie 等同于账号登录态，包含 `__puus` 会话密钥，**不要分享给任何人，也不要提交到 Git**。

点「校验 Cookie」会显示昵称、会员类型和空间用量，同时会额外探测一次网盘接口，确保不是「账号能读但网盘接口不可用」的状态。

### 2. aria2

| 字段 | 说明 | 示例 |
|---|---|---|
| RPC 地址 | aria2 的 JSON-RPC 地址 | 容器内互访：`http://172.17.0.1:6800/jsonrpc`<br>跨机访问：`http://192.168.1.10:6800/jsonrpc` |
| RPC 密钥 | aria2 的 `rpc-secret`，没有留空 | `your-rpc-secret` |
| 下载目录 | **aria2 容器内的路径**，不是宿主机路径 | `/downloads` |
| 并发线程数 | 同时作为 `split` 与 `max-connection-per-server`，范围 1–64 | `16` |

> ⚠️ `172.17.0.1` 是 Docker 默认网桥的网关地址，容器访问**宿主机**上的 aria2 时用它最稳。
> 如果 QuarkPicker 跑在别的机器上，要换成 aria2 所在机器的局域网 IP。

**关于并发线程数**：夸克基本按连接数分配带宽，所以这个值对速度影响很大。但要注意：

- 它不能超过 aria2 全局配置里的 `max-connection-per-server`，否则会被 aria2 截断
- 并发过高容易触发夸克风控（表现为限速、`403`、或直链直接失效），建议 16–32 起步，确认稳定再往上调
- 本工具同时把 `min-split-size` 压到 `5M`，让分片足够细，否则连接数会被分片粒度卡住

「测试连接」会显示 aria2 的全局连接上限，方便你判断能开多大。

「测试连接」会返回 aria2 版本、当前活动任务数和等待数。

### 3. 子文件夹

主界面底部的「子文件夹」会拼在 aria2 下载目录后面：

| 子文件夹 | 实际落盘目录 |
|---|---|
| 留空 | `/downloads` |
| `电影` | `/downloads/电影` |
| `电影/2024` | `/downloads/电影/2024` |

目录不存在 aria2 会自动创建。路径中的 `..` 会被过滤掉。

### 4. 配置文件示例

完整的 `data/config.json`：

```json
{
  "quark_cookie": "<你的 Cookie>",
  "aria2_rpc": "http://172.17.0.1:6800/jsonrpc",
  "aria2_secret": "your-rpc-secret",
  "aria2_dir": "/downloads",
  "aria2_threads": 16,
  "save_path": "/来自：分享",
  "pick_strategy": "best",
  "delete_after_push": false
}
```

也可以直接改这个文件，改完重启容器生效。仓库里的 `config.example.json` 是模板。

---

## 使用

1. 粘贴分享链接（整段分享文案也行，提取码 `pwd=xxxx` 会自动识别）
2. 点「解析」，目录会自动递归展开成文件列表
3. 点「智能勾选」，或手动勾选你要的版本
4. 需要的话调整「转存目录」和「子文件夹」
5. 点「推送到 aria2」

文件名里的 `2160p` / `REMUX` / `x265` / `TrueHD` 这类关键词会自动高亮，方便一眼分辨版本差异。

### 智能勾选规则

按**父目录**分组，然后：

- 目录里只有 1 个文件 → 选中
- 目录里检测到集数标记（`S01E01` / `第01集` / `EP01`）→ **全部选中**（剧集不合并）
- 目录里多个文件且无集数标记 → 视为同一部作品的多个版本，**只选一个**

评分维度：分辨率 > 来源（REMUX / BluRay / WEB-DL）> 编码 > 音轨 > 位深，同分时体积大的优先。

| 策略 | 行为 |
|---|---|
| 最高画质 | 综合评分最高，同分选体积大的 |
| 体积最大 | 直接比体积，通常等于画质最好 |
| 体积最小 | 选最小的，适合只要「能看就行」 |

---

## 常见问题

**解析报「链接失效或提取码错误」**
分享链接过期了，或者提取码不对。有些分享还要求登录账号才能看，确认 Cookie 有效。

**Cookie 校验通过，但操作时返回 `500 inner error`**
99% 是 Cookie 带了 `Cookie: ` 前缀，或者 Cookie 已过期。重新抓一次，注意只复制值。

**aria2 测试连接失败 / Read timed out**
- 地址写错：容器互访用 `172.17.0.1`，跨机用局域网 IP
- 密钥不对：检查 aria2 配置文件里的 `rpc-secret`
- aria2 负载过高：`split` 和 `max-connection-per-server` 开太大（比如 64）时，磁盘 IO 打满会让 RPC 响应超时，建议降到 16

**推送成功但没有文件出现**
检查 aria2 的 `dir` 是否为**容器内路径**。宿主机路径和容器内路径不是一回事。

**重复推送同一个文件**
夸克会生成 `xxx(1).mkv` 这样的副本。工具做了「转存前快照 → 转存后对比差异」的检测，但仍建议不要重复推送。

**下载速度慢**
夸克按连接数分配带宽。本工具默认 `aria2_threads=16`（同时用于 `split` 和 `max-connection-per-server`），
可以在「设置」页调高到 32 或 64 再试；同时确认 aria2 全局的 `max-connection-per-server` 不低于这个值，
否则会被截断。并发过高会触发风控，别一步拉满。

---

## 技术说明

| 步骤 | 接口 |
|---|---|
| 取 stoken | `POST /1/clouddrive/share/sharepage/token` |
| 列分享文件 | `GET /1/clouddrive/share/sharepage/detail` |
| 转存 | `POST /1/clouddrive/share/sharepage/save` |
| 查任务状态 | `GET /1/clouddrive/task` |
| 列自己网盘 | `GET /1/clouddrive/file/sort` |
| 取直链 | `POST /1/clouddrive/file/download` |
| 推下载 | `aria2.addUri`（JSON-RPC） |

夸克这套接口是**非官方**的，参数细节（`pr` / `fr` / `__dt` / `__t` / `ver` 等）会随网页端改版变化，随时可能失效。

---

## 致谢

本项目的诞生离不开 **[quark-auto-save](https://github.com/Cp0204/quark-auto-save)**（作者 [Cp0204](https://github.com/Cp0204)）。

- 夸克网盘这套非官方 API 的调用方式、参数细节、各种边界处理，都是照着 QAS 的源码学的，没有它踩过的坑，这个项目不可能这么快跑通
- 配置结构、插件思路、默认转存路径 `/来自：分享` 也都源自 QAS
- 如果你需要的是**订阅追更**（同一个分享链接持续更新、自动转存、自动整理命名、刷新媒体库），QAS 才是更合适的选择，功能远比本项目完整

QuarkPicker 只是补上了它的一个空白：**在单次下载时，让你自己挑文件**。

感谢 Cp0204 的开源工作。

## 免责声明

- 本项目仅用于**个人学习和自用**，请勿用于任何商业用途
- 使用的是夸克网盘的非官方接口，不保证稳定性，账号风险自行承担
- Cookie 属于敏感凭据，请妥善保管，不要提交到任何公开仓库
- 请遵守你所在地区的法律法规以及夸克网盘的用户协议

## License

[MIT](LICENSE)
