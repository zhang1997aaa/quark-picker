#!/usr/bin/env python3
"""QuarkPicker - 夸克分享选择性下载到 aria2

独立应用：
  - 页面内配置 Cookie / aria2，配置持久化到 JSON
  - Cookie 与 aria2 连接均可在页面上校验
  - 按清晰度自动勾选（同目录多版本只留一个）
  - 解析 -> 勾选 -> 转存 -> 取直链 -> 推 aria2
"""
import json
import os
import random
import re
import threading
import time
import traceback
from datetime import datetime

import requests
from flask import Flask, Response, jsonify, request

BASE = "https://drive-pc.quark.cn"
UA = ("Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 "
      "(KHTML, like Gecko) quark-cloud-drive/3.14.2 Chrome/112.0.5615.165 "
      "Electron/24.1.3.8 Safari/537.36 Channel/pckk_other_ch")

_HERE = os.path.dirname(os.path.abspath(__file__))
_DEFAULT_CFG = ("/data/config.json" if os.path.isdir("/data")
                else os.path.join(_HERE, "data", "config.json"))
CONFIG_PATH = os.environ.get("CONFIG_PATH") or _DEFAULT_CFG

DEFAULT_CONFIG = {
    "quark_cookie": os.environ.get("QUARK_COOKIE", ""),
    "aria2_rpc": os.environ.get("ARIA2_RPC", "http://172.17.0.1:6800/jsonrpc"),
    "aria2_secret": os.environ.get("ARIA2_SECRET", ""),
    "aria2_dir": os.environ.get("ARIA2_DIR", "/downloads"),
    "aria2_threads": 16,
    "save_path": os.environ.get("QUARK_SAVE_PATH", "/来自：分享"),
    "pick_strategy": "best",
    "delete_after_push": False,
}

_cfg_lock = threading.Lock()
app = Flask(__name__)


def load_config():
    with _cfg_lock:
        cfg = dict(DEFAULT_CONFIG)
        if os.path.exists(CONFIG_PATH):
            try:
                with open(CONFIG_PATH, encoding="utf-8") as f:
                    cfg.update(json.load(f) or {})
            except Exception:
                pass
        return cfg


def save_config(cfg):
    with _cfg_lock:
        d = os.path.dirname(CONFIG_PATH)
        if d:
            os.makedirs(d, exist_ok=True)
        tmp = CONFIG_PATH + ".tmp"
        with open(tmp, "w", encoding="utf-8") as f:
            json.dump(cfg, f, ensure_ascii=False, indent=2)
        os.replace(tmp, CONFIG_PATH)


class QuarkError(Exception):
    pass


class Quark:
    def __init__(self, cookie):
        if not cookie or not cookie.strip():
            raise QuarkError("还没有配置 Cookie，请到「设置」里填写")
        self.cookie = cookie.strip()
        self.s = requests.Session()
        self.s.headers.update({
            "cookie": self.cookie,
            "user-agent": UA,
            "content-type": "application/json;charset=UTF-8",
            "origin": "https://pan.quark.cn",
            "referer": "https://pan.quark.cn/",
        })

    def req(self, method, path, params=None, **kw):
        p = dict(params or {})
        p.setdefault("pr", "ucpro")
        p.setdefault("fr", "pc")
        p.setdefault("uc_param_str", "")
        p.setdefault("__dt", int(random.uniform(1, 5) * 60 * 1000))
        p.setdefault("__t", int(datetime.now().timestamp()))
        r = self.s.request(method, BASE + path, params=p, timeout=30, **kw)
        try:
            return r.json()
        except ValueError:
            raise QuarkError(f"非 JSON 响应 {r.status_code}: {r.text[:200]}")

    # ---- 账号 ----
    def account(self):
        r = self.s.get("https://pan.quark.cn/account/info",
                       params={"fr": "pc", "platform": "pc"}, timeout=15).json()
        data = r.get("data")
        if not data:
            raise QuarkError(r.get("message") or "账号信息获取失败")
        return data

    def member(self):
        try:
            r = self.req("GET", "/1/clouddrive/member")
            return r.get("data") or {}
        except Exception:
            return {}

    def check(self):
        """完整校验：账号信息 + 网盘接口可用性"""
        info = self.account()
        nick = info.get("nickname", "")
        probe = self.req("GET", "/1/clouddrive/file/sort", params={
            "pdir_fid": "0", "_page": 1, "_size": 1,
            "_fetch_total": 1, "_sort": "file_type:asc,updated_at:desc",
        })
        if probe.get("code") != 0:
            raise QuarkError(
                f"账号可用（{nick}），但网盘接口返回异常: "
                f"{probe.get('message') or probe.get('code')}")
        mem = self.member()
        return {
            "nickname": nick,
            "member": mem.get("member_type", "") or "普通用户",
            "total": int(mem.get("total_capacity") or 0),
            "used": int(mem.get("use_capacity") or 0),
        }

    # ---- 分享 ----
    def stoken(self, pwd_id, passcode=""):
        r = self.req("POST", "/1/clouddrive/share/sharepage/token",
                     json={"pwd_id": pwd_id, "passcode": passcode})
        if r.get("status") != 200:
            raise QuarkError(r.get("message") or "链接失效或提取码错误")
        return r["data"]["stoken"]

    def list_share(self, pwd_id, stoken, pdir_fid="0"):
        out, page = [], 1
        while True:
            r = self.req("GET", "/1/clouddrive/share/sharepage/detail", params={
                "pwd_id": pwd_id, "stoken": stoken, "pdir_fid": pdir_fid,
                "force": "0", "_page": page, "_size": "50",
                "_fetch_banner": "0", "_fetch_share": "0",
                "_fetch_total": "1", "_sort": "file_type:asc,updated_at:desc",
                "ver": "2", "fetch_share_full_path": 0,
            })
            if r.get("code") != 0:
                raise QuarkError(r.get("message") or "读取分享内容失败")
            lst = r["data"]["list"]
            if not lst:
                break
            out += lst
            if len(out) >= r["metadata"]["_total"]:
                break
            page += 1
        return out

    # ---- 自己的网盘 ----
    def ls(self, fid):
        out, page = [], 1
        while True:
            r = self.req("GET", "/1/clouddrive/file/sort", params={
                "pdir_fid": fid, "_page": page, "_size": "50",
                "_fetch_total": "1", "_fetch_sub_dirs": "0",
                "_sort": "file_type:asc,updated_at:desc",
                "_fetch_full_path": 0, "fetch_all_file": 1,
                "fetch_risk_file_name": 1,
            })
            if r.get("code") != 0:
                raise QuarkError(r.get("message") or "列网盘目录失败")
            lst = r["data"]["list"]
            if not lst:
                break
            out += lst
            if len(out) >= r["metadata"]["_total"]:
                break
            page += 1
        return out

    def fids_by_path(self, paths):
        r = self.req("POST", "/1/clouddrive/file/info/path_list",
                     json={"file_path": paths[:50], "namespace": "0"})
        if r.get("code") != 0:
            return []
        return r["data"]

    def mkdir(self, path):
        r = self.req("POST", "/1/clouddrive/file",
                     json={"pdir_fid": "0", "file_name": "",
                           "dir_path": path, "dir_init_lock": False})
        if r.get("code") != 0:
            raise QuarkError(r.get("message") or "创建网盘目录失败")
        return r["data"]["fid"]

    def ensure_dir(self, path):
        path = "/" + (path or "").strip("/")
        if path == "/":
            return "0"
        got = self.fids_by_path([path])
        if got and got[0].get("fid"):
            return got[0]["fid"]
        return self.mkdir(path)

    def save(self, fid_list, token_list, to_fid, pwd_id, stoken):
        r = self.req("POST", "/1/clouddrive/share/sharepage/save",
                     json={"fid_list": fid_list, "fid_token_list": token_list,
                           "to_pdir_fid": to_fid, "pwd_id": pwd_id,
                           "stoken": stoken, "pdir_fid": "0", "scene": "link"})
        if r.get("code") != 0:
            raise QuarkError(r.get("message") or "转存失败")
        return r["data"]["task_id"]

    def wait_task(self, task_id, timeout=240):
        t0 = time.time()
        idx = 0
        while time.time() - t0 < timeout:
            r = self.req("GET", "/1/clouddrive/task",
                         params={"task_id": task_id, "retry_index": idx})
            if r.get("status") != 200:
                raise QuarkError(r.get("message") or "转存任务查询失败")
            if r["data"].get("status") == 2:
                return True
            idx += 1
            time.sleep(0.8)
        raise QuarkError("等待转存完成超时")

    def download(self, fids):
        p = {"pr": "ucpro", "fr": "pc", "uc_param_str": ""}
        r = self.s.post(BASE + "/1/clouddrive/file/download", params=p,
                        json={"fids": fids}, timeout=30)
        try:
            body = r.json()
        except ValueError:
            raise QuarkError(f"取直链返回非 JSON: {r.text[:200]}")
        ck = "; ".join(f"{k}={v}" for k, v in r.cookies.get_dict().items())
        return body, ck

    def delete(self, fids):
        r = self.req("POST", "/1/clouddrive/file/delete",
                     json={"action_type": 2, "filelist": fids,
                           "exclude_fids": []})
        tid = (r.get("data") or {}).get("task_id")
        if tid:
            try:
                self.wait_task(tid)
            except Exception:
                pass
        return r.get("code") == 0


# ---------------- aria2 ----------------

def aria2_call(cfg, method, params):
    payload = {"jsonrpc": "2.0", "id": "quark-picker",
               "method": method, "params": params}
    r = requests.post(cfg["aria2_rpc"], json=payload, timeout=20).json()
    if "error" in r:
        raise QuarkError(f"aria2: {r['error'].get('message')}")
    return r.get("result")


def aria2_auth(cfg):
    secret = cfg.get("aria2_secret") or ""
    return [f"token:{secret}"] if secret else []


def aria2_add(cfg, url, name, cookie, subdir=""):
    base = (cfg.get("aria2_dir") or "/downloads").rstrip("/")
    sub = (subdir or "").strip().strip("/")
    if sub:
        parts = [p for p in sub.split("/") if p and p not in (".", "..")]
        sub = "/".join(parts)
    target = base + ("/" + sub if sub else "")
    try:
        threads = int(cfg.get("aria2_threads") or 16)
    except (TypeError, ValueError):
        threads = 16
    threads = max(1, min(64, threads))
    params = aria2_auth(cfg) + [[url], {
        "dir": target,
        "out": name,
        "header": [f"Cookie: {cookie}", f"User-Agent: {UA}"],
        "split": str(threads),
        "max-connection-per-server": str(threads),
        "min-split-size": "5M",
    }]
    return aria2_call(cfg, "aria2.addUri", params)


# ---------------- 解析辅助 ----------------

def flatten_share(q, pwd_id, stoken, fid="0", prefix="", depth=0, acc=None):
    if acc is None:
        acc = []
    if depth > 6 or len(acc) > 3000:
        return acc
    for f in q.list_share(pwd_id, stoken, fid):
        name = f["file_name"]
        path = f"{prefix}/{name}" if prefix else name
        if f.get("dir"):
            flatten_share(q, pwd_id, stoken, f["fid"], path, depth + 1, acc)
        else:
            acc.append({
                "fid": f["fid"],
                "token": f.get("share_fid_token", ""),
                "name": name,
                "path": path,
                "size": int(f.get("size") or 0),
                "dir": False,
            })
    return acc


# ---------------- 路由 ----------------

@app.route("/")
def index():
    return Response(HTML, mimetype="text/html; charset=utf-8")


@app.route("/api/config", methods=["GET"])
def api_config_get():
    cfg = load_config()
    return jsonify(ok=True, config=cfg)


@app.route("/api/config", methods=["POST"])
def api_config_post():
    body = request.get_json(force=True, silent=True) or {}
    cfg = load_config()
    for key in ("quark_cookie", "aria2_rpc", "aria2_secret", "aria2_dir",
                "aria2_threads", "save_path", "pick_strategy",
                "delete_after_push"):
        if key in body:
            cfg[key] = body[key]
    save_config(cfg)
    return jsonify(ok=True)


@app.route("/api/check/quark", methods=["POST"])
def api_check_quark():
    body = request.get_json(force=True, silent=True) or {}
    cookie = (body.get("cookie") or load_config().get("quark_cookie") or "").strip()
    if cookie.lower().startswith("cookie:"):
        cookie = cookie[len("cookie:"):].strip()
    try:
        q = Quark(cookie)
        info = q.check()
        return jsonify(ok=True, **info)
    except QuarkError as e:
        return jsonify(ok=False, error=str(e))
    except Exception as e:
        return jsonify(ok=False, error=f"{type(e).__name__}: {e}")


@app.route("/api/check/aria2", methods=["POST"])
def api_check_aria2():
    body = request.get_json(force=True, silent=True) or {}
    cfg = load_config()
    for k in ("aria2_rpc", "aria2_secret", "aria2_dir"):
        if body.get(k):
            cfg[k] = body[k]
    try:
        ver = aria2_call(cfg, "aria2.getVersion", aria2_auth(cfg)).get("version")
        stat = aria2_call(cfg, "aria2.getGlobalStat", aria2_auth(cfg)) or {}
        opts = aria2_call(cfg, "aria2.getGlobalOption", aria2_auth(cfg)) or {}
        return jsonify(ok=True, version=ver,
                       active=stat.get("numActive", "0"),
                       waiting=stat.get("numWaiting", "0"),
                       speed=stat.get("downloadSpeed", "0"),
                       max_conn=opts.get("max-connection-per-server", "?"),
                       min_split=opts.get("min-split-size", "?"),
                       configured=cfg.get("aria2_threads", 16))
    except Exception as e:
        return jsonify(ok=False, error=f"{type(e).__name__}: {e}")


@app.route("/api/parse", methods=["POST"])
def api_parse():
    body = request.get_json(force=True, silent=True) or {}
    url = (body.get("url") or "").strip()
    m = re.search(r"/s/([0-9a-zA-Z]+)", url)
    if not m:
        return jsonify(ok=False, error="链接里找不到 /s/xxxxx 形式的分享 ID")
    pwd_id = m.group(1)
    pm = re.search(r"(?:pwd=|提取码[:：]?\s*)([0-9a-zA-Z]{4})", url)
    passcode = pm.group(1) if pm else (body.get("passcode") or "").strip()
    cfg = load_config()
    try:
        q = Quark(cfg.get("quark_cookie"))
        st = q.stoken(pwd_id, passcode)
        items = flatten_share(q, pwd_id, st)
        return jsonify(ok=True, pwd_id=pwd_id, stoken=st,
                       passcode=passcode, items=items,
                       save_path=cfg.get("save_path"),
                       strategy=cfg.get("pick_strategy"))
    except QuarkError as e:
        return jsonify(ok=False, error=str(e))
    except Exception as e:
        return jsonify(ok=False, error=f"{type(e).__name__}: {e}")


@app.route("/api/push", methods=["POST"])
def api_push():
    body = request.get_json(force=True, silent=True) or {}
    pwd_id = body.get("pwd_id")
    stoken = body.get("stoken")
    cfg = load_config()
    save_path = (body.get("save_path") or cfg.get("save_path") or "/来自：分享").strip()
    subdir = (body.get("subdir") or "").strip()
    selected = body.get("items") or []

    def gen():
        def emit(evt, msg, **kw):
            data = {"evt": evt, "msg": msg}
            data.update(kw)
            return "data: " + json.dumps(data, ensure_ascii=False) + "\n\n"

        try:
            if not selected:
                yield emit("error", "没有选中任何文件")
                return
            q = Quark(cfg.get("quark_cookie"))
            yield emit("log", f"转存目标: {save_path}")
            dl_dir = (cfg.get("aria2_dir") or "/downloads").rstrip("/")
            sub = (subdir or "").strip().strip("/")
            yield emit("log", f"下载目录: {dl_dir}{('/' + sub) if sub else '（根目录）'}")

            targets = []
            for it in selected:
                if it.get("dir"):
                    yield emit("log", f"展开目录 {it['name']}")
                    targets += collect_files(q, pwd_id, stoken, it["fid"], it["name"])
                else:
                    targets.append(({"fid": it["fid"],
                                     "file_name": it["name"],
                                     "size": it.get("size", 0),
                                     "share_fid_token": it.get("token", "")},
                                    it["name"]))
            if not targets:
                yield emit("error", "选中项里没有可下载的文件")
                return
            total = sum(int(f.get("size") or 0) for f, _ in targets)
            yield emit("log", f"待处理 {len(targets)} 个，合计 {total / 1024**3:.2f} GB")

            to_fid = q.ensure_dir(save_path)
            try:
                before = {x["fid"] for x in q.ls(to_fid)}
            except QuarkError:
                before = set()

            fid_list = [f["fid"] for f, _ in targets]
            token_list = [f.get("share_fid_token", "") for f, _ in targets]
            yield emit("log", f"转存 {len(fid_list)} 项 …")
            task_id = q.save(fid_list, token_list, to_fid, pwd_id, stoken)
            q.wait_task(task_id)
            yield emit("log", "转存完成")

            after = q.ls(to_fid)
            new_files = [x for x in after
                         if x["fid"] not in before and not x.get("dir")]
            if not new_files:
                wanted = {f["file_name"] for f, _ in targets}
                new_files = [x for x in after
                             if not x.get("dir") and x.get("file_name") in wanted]
                if new_files:
                    yield emit("warn", "未检测到新增，按文件名匹配到已有文件")
            if not new_files:
                yield emit("error", "拿不到可下载的文件 ID")
                return

            yield emit("log", f"取直链（{len(new_files)} 个）")
            dl, ck = q.download([x["fid"] for x in new_files])
            if dl.get("code") != 0:
                yield emit("error", f"取直链失败: {dl.get('message')}")
                return
            urls = dl.get("data") or []
            use_cookie = ck or cfg.get("quark_cookie")

            ok = 0
            for idx, item in enumerate(urls):
                name = item.get("file_name", f"file{idx}")
                url = item.get("download_url")
                if not url:
                    yield emit("warn", f"无直链，跳过: {name}")
                    continue
                try:
                    gid = aria2_add(cfg, url, name, use_cookie, subdir)
                    ok += 1
                    yield emit("done", name, gid=gid,
                               size=int(item.get("size") or 0))
                except Exception as e:
                    yield emit("error", f"{name}: {e}")

            if cfg.get("delete_after_push") and ok:
                yield emit("log", "按配置清理云端副本 …")
                try:
                    q.delete([x["fid"] for x in new_files])
                    yield emit("log", "云端副本已移入回收站")
                except Exception as e:
                    yield emit("warn", f"清理失败: {e}")

            yield emit("finish", f"已推送 {ok}/{len(urls)} 个任务", count=ok)
        except QuarkError as e:
            yield emit("error", str(e))
        except Exception as e:
            yield emit("error", f"{type(e).__name__}: {e}")
            traceback.print_exc()

    return Response(gen(), mimetype="text/event-stream",
                    headers={"Cache-Control": "no-cache",
                             "X-Accel-Buffering": "no"})


def collect_files(q, pwd_id, stoken, fid, prefix="", depth=0):
    if depth > 8:
        return []
    out = []
    for f in q.list_share(pwd_id, stoken, fid):
        name = f["file_name"]
        path = f"{prefix}/{name}" if prefix else name
        if f.get("dir"):
            out += collect_files(q, pwd_id, stoken, f["fid"], path, depth + 1)
        else:
            out.append((f, path))
    return out


HTML = r"""<!doctype html>
<html lang="zh-CN">
<head>
<meta charset="utf-8">
<meta name="viewport" content="width=device-width, initial-scale=1">
<title>QuarkPicker</title>
<style>
  :root{
    --bg:#0f1115; --panel:#171a21; --line:#262b36; --fg:#e6e9ef;
    --dim:#8b93a3; --acc:#4f8cff; --ok:#33c47a; --warn:#e0a53a; --err:#e85c5c;
  }
  *{box-sizing:border-box}
  body{margin:0;background:var(--bg);color:var(--fg);
       font:14px/1.65 -apple-system,"Segoe UI",system-ui,"Microsoft YaHei",sans-serif}
  .wrap{max-width:1100px;margin:0 auto;padding:24px 18px 64px}
  header{display:flex;align-items:center;gap:16px;margin-bottom:20px;flex-wrap:wrap}
  h1{font-size:19px;margin:0;font-weight:600;letter-spacing:.3px}
  .tabs{display:flex;gap:6px;background:#12151b;padding:4px;border-radius:9px;
        border:1px solid var(--line)}
  .tabs button{background:transparent;color:var(--dim);border:0;padding:6px 16px;
        border-radius:6px;cursor:pointer;font-size:13px}
  .tabs button.on{background:var(--acc);color:#fff}
  .card{background:var(--panel);border:1px solid var(--line);border-radius:10px;
        padding:16px;margin-bottom:14px}
  .card h2{font-size:13px;margin:0 0 12px;color:var(--dim);font-weight:500;
        letter-spacing:.5px;text-transform:uppercase}
  .row{display:flex;gap:10px;flex-wrap:wrap;align-items:center}
  input[type=text],textarea,select{background:#0c0e12;border:1px solid var(--line);
        color:var(--fg);padding:9px 12px;border-radius:8px;font-size:13px;
        outline:none;font-family:inherit}
  input[type=text]:focus,textarea:focus,select:focus{border-color:var(--acc)}
  input[type=text]{flex:1;min-width:200px}
  textarea{width:100%;min-height:110px;resize:vertical;
        font-family:ui-monospace,Consolas,monospace;font-size:12px;line-height:1.5}
  button{background:var(--acc);color:#fff;border:0;padding:9px 16px;border-radius:8px;
        font-size:13px;cursor:pointer;font-weight:500}
  button:disabled{opacity:.45;cursor:not-allowed}
  button.ghost{background:#232936;border:1px solid var(--line);color:var(--fg)}
  button.sm{padding:6px 12px;font-size:12px}
  table{width:100%;border-collapse:collapse;font-size:13px}
  th{text-align:left;color:var(--dim);font-weight:500;padding:8px 6px;
     border-bottom:1px solid var(--line);position:sticky;top:0;background:var(--panel)}
  td{padding:7px 6px;border-bottom:1px solid #1d222c}
  tr:hover td{background:#1b1f28}
  .list{max-height:52vh;overflow:auto;border:1px solid var(--line);border-radius:8px}
  .name{word-break:break-all;line-height:1.5}
  .tag{display:inline-block;padding:1px 5px;border-radius:4px;font-size:11px;
       background:#232936;color:#9fb4d8;margin:0 2px}
  .tag.res{background:#1f3a5c;color:#8fc0ff}
  .tag.code{background:#3a2a4d;color:#c9a6ff}
  .tag.audio{background:#1f4033;color:#7fd6a8}
  .tag.src{background:#4a3620;color:#e5b96b}
  .size{color:var(--dim);white-space:nowrap;text-align:right;font-size:12px}
  .bar{display:flex;justify-content:space-between;align-items:center;gap:12px;
       margin-top:12px;flex-wrap:wrap}
  .sum{color:var(--dim);font-size:13px}
  .sum b{color:var(--fg)}
  #log{font-family:ui-monospace,Consolas,monospace;font-size:12px;
       max-height:230px;overflow:auto;color:#b7c0d0;white-space:pre-wrap}
  .l-ok{color:var(--ok)} .l-err{color:var(--err)}
  .l-warn{color:var(--warn)} .l-dim{color:var(--dim)}
  .empty{color:var(--dim);text-align:center;padding:40px 0;font-size:13px}
  .hint{color:var(--dim);font-size:12px;margin-top:8px;line-height:1.6}
  .status{font-size:12px;margin-left:4px}
  .status.ok{color:var(--ok)} .status.err{color:var(--err)}
  .field{margin-bottom:12px}
  .field label{display:block;font-size:12px;color:var(--dim);margin-bottom:5px}
  .grid2{display:grid;grid-template-columns:1fr 1fr;gap:12px}
  @media(max-width:640px){.grid2{grid-template-columns:1fr}}
  .grouptag{font-size:11px;color:#7f8da3;margin-left:6px}
  .flabel{min-width:62px;color:var(--dim);font-size:13px;white-space:nowrap}
  .hidden{display:none}
</style>
</head>
<body>
<div class="wrap">
  <header>
    <h1>QuarkPicker</h1>
    <div class="tabs">
      <button class="on" data-tab="main">下载</button>
      <button data-tab="settings">设置</button>
    </div>
    <span class="hint" id="acct" style="margin:0"></span>
  </header>

  <!-- ============ 主界面 ============ -->
  <section id="tab-main">
    <div class="card">
      <div class="row">
        <input id="url" type="text" placeholder="粘贴夸克分享链接或整段分享文案（含提取码也行）">
        <button id="btnParse">解析</button>
      </div>
      <div class="hint" id="parseHint">支持带 #/list/share/... 后缀的链接，提取码会自动识别</div>
    </div>

    <div class="card">
      <div class="list">
        <table>
          <thead>
            <tr>
              <th style="width:34px"><input type="checkbox" id="chkAll"></th>
              <th>文件</th>
              <th style="width:96px;text-align:right">大小</th>
            </tr>
          </thead>
          <tbody id="tbody">
            <tr><td colspan="3"><div class="empty">还没有解析结果</div></td></tr>
          </tbody>
        </table>
      </div>
      <div class="bar">
        <div class="row">
          <button class="ghost sm" id="btnSmart">智能勾选</button>
          <select id="strategy">
            <option value="best">最高画质</option>
            <option value="large">体积最大</option>
            <option value="small">体积最小</option>
          </select>
          <button class="ghost sm" id="btnClear">清空</button>
        </div>
        <div class="sum">已选 <b id="cnt">0</b> 项 · 合计 <b id="sum">0 GB</b></div>
      </div>
      <div class="bar">
        <span class="flabel">转存目录</span>
        <input id="savePath" type="text" placeholder="/来自：分享">
      </div>
      <div class="bar">
        <span class="flabel">子文件夹</span>
        <input id="subdir" type="text" placeholder="留空 = 直接下到 aria2 根目录">
        <button id="btnPush" disabled>推送到 aria2</button>
      </div>
      <div class="hint" id="subdirHint"></div>
    </div>

    <div class="card">
      <div id="log"><span class="l-dim">等待操作…</span></div>
    </div>
  </section>

  <!-- ============ 设置 ============ -->
  <section id="tab-settings" class="hidden">
    <div class="card">
      <h2>夸克 Cookie</h2>
      <textarea id="cfgCookie" placeholder="粘贴浏览器里的完整 Cookie（不要带开头的 Cookie: 前缀）"></textarea>
      <div class="row" style="margin-top:10px">
        <button class="ghost sm" id="btnCheckQuark">校验 Cookie</button>
        <span class="status" id="stQuark"></span>
      </div>
      <div class="hint">
        获取方式：浏览器打开 pan.quark.cn 并登录 → F12 → Network → 刷新页面 →
        点任意一个发往 quark.cn 的请求 → Request Headers 里的 <code>cookie:</code> →
        只复制冒号后面的值。注意不要带 <code>Cookie: </code> 前缀，否则夸克接口会返回 500。
      </div>
    </div>

    <div class="card">
      <h2>aria2</h2>
      <div class="field">
        <label>RPC 地址</label>
        <input id="cfgAriaRpc" type="text" placeholder="http://172.17.0.1:6800/jsonrpc">
      </div>
      <div class="grid2">
        <div class="field">
          <label>RPC 密钥（secret）</label>
          <input id="cfgAriaSecret" type="text" placeholder="没有就留空">
        </div>
        <div class="field">
          <label>下载目录（aria2 容器内路径）</label>
          <input id="cfgAriaDir" type="text" placeholder="/downloads">
        </div>
      </div>
      <div class="field">
        <label>并发线程数（1 – 64）</label>
        <input id="cfgAriaThreads" type="text" placeholder="16">
        <div class="hint">
          同时作为 <code>split</code> 和 <code>max-connection-per-server</code>。
          夸克按连接数给带宽，调高明显提速；但并发过高容易触发风控，建议 16 – 32，务必先确认 aria2 的
          <code>max-connection-per-server</code> 全局值不小于它。
        </div>
      </div>
      <div class="row">
        <button class="ghost sm" id="btnCheckAria">测试连接</button>
        <span class="status" id="stAria"></span>
      </div>
    </div>

    <div class="card">
      <h2>默认行为</h2>
      <div class="grid2">
        <div class="field">
          <label>网盘转存目录</label>
          <input id="cfgSavePath" type="text" placeholder="/来自：分享">
        </div>
        <div class="field">
          <label>智能勾选策略</label>
          <select id="cfgStrategy" style="width:100%;padding:9px 12px">
            <option value="best">最高画质</option>
            <option value="large">体积最大</option>
            <option value="small">体积最小</option>
          </select>
        </div>
      </div>
      <div class="field">
        <label>
          <input type="checkbox" id="cfgDelete"> 推送成功后删除云端副本（移入回收站）
        </label>
      </div>
      <div class="row">
        <button id="btnSaveCfg">保存设置</button>
        <span class="status" id="stSave"></span>
      </div>
    </div>
  </section>
</div>

<script>
const $ = s => document.querySelector(s);
const state = {pwd_id:null, stoken:null, items:[], selected:new Set()};

/* ---------- 工具 ---------- */
function fmt(n){
  if(!n) return '-';
  const g = n/1024/1024/1024;
  if(g >= 1) return g.toFixed(2)+' GB';
  return (n/1024/1024).toFixed(0)+' MB';
}
function esc(s){
  return String(s).replace(/[<>&"]/g, c =>
    ({'<':'&lt;','>':'&gt;','&':'&amp;','"':'&quot;'}[c]));
}

/* ---------- 标签高亮 ---------- */
const TAG_RULES = [
  [/\b(2160p|4K|UHD|1080p|720p|480p)\b/gi, 'res'],
  [/\b(x265|H\.?265|HEVC|x264|H\.?264|AVC|10Bit|8Bit)\b/gi, 'code'],
  [/\b(TrueHD|Atmos|DDP|EAC3|DTS(-HD)?|AAC|AC3|5\.1|7\.1|3Audios)\b/gi, 'audio'],
  [/\b(BluRay|REMUX|WEB-?DL|WEBRip|HDRip|BD1080P|BDrip|HDTV)\b/gi, 'src'],
];
function highlight(text){
  let out = esc(text);
  for(const [re, cls] of TAG_RULES){
    out = out.replace(re, m => `<span class="tag ${cls}">${m}</span>`);
  }
  return out;
}

/* ---------- 画质评分 ---------- */
const SCORE = [
  [/2160p|\b4k\b|\buhd\b/i, 1000],
  [/1080p/i, 800],
  [/720p/i, 500],
  [/480p/i, 200],
  [/remux/i, 600],
  [/blu-?ray|bdrip|bd1080p|\bbd\b/i, 400],
  [/web-?dl/i, 300],
  [/webrip/i, 250],
  [/hdtv/i, 100],
  [/x265|h\.?265|hevc/i, 60],
  [/x264|h\.?264|avc/i, 30],
  [/atmos/i, 80],
  [/truehd/i, 70],
  [/dts-?hd/i, 60],
  [/dts/i, 40],
  [/ddp|eac3|dd\+/i, 40],
  [/ac3|aac/i, 15],
  [/10bit/i, 20],
  [/8bit/i, 5],
];
function scoreOf(name){
  let s = 0;
  for(const [re, v] of SCORE) if(re.test(name)) s += v;
  return s;
}

/* ---------- 集数检测（剧集不合并） ---------- */
const EPISODE_RE = /(?:S\d{1,2}\s*E\d{1,4})|(?:\bEP?\s*\d{1,4}\b)|(?:第\s*\d{1,4}\s*[集话期回])/i;

/* ---------- 按目录分组 ---------- */
function groupByDir(items){
  const m = new Map();
  items.forEach((it, i) => {
    const p = it.path || it.name;
    const k = p.includes('/') ? p.slice(0, p.lastIndexOf('/')) : '';
    if(!m.has(k)) m.set(k, []);
    m.get(k).push(i);
  });
  return m;
}

/* ---------- 渲染 ---------- */
let groupInfo = new Map();   // index -> {dir, count, best}

function render(){
  const tb = $('#tbody');
  if(!state.items.length){
    tb.innerHTML = '<tr><td colspan="3"><div class="empty">没有匹配的内容</div></td></tr>';
    return;
  }
  const groups = groupByDir(state.items);
  groupInfo = new Map();
  for(const [dir, idxs] of groups){
    const names = idxs.map(i => state.items[i].name);
    const mergeable = idxs.length > 1 && !names.some(n => EPISODE_RE.test(n));
    let bestIdx = idxs[0];
    for(const i of idxs){
      if(scoreOf(state.items[i].name) > scoreOf(state.items[bestIdx].name)) bestIdx = i;
    }
    for(const i of idxs){
      groupInfo.set(i, {dir, count: idxs.length, mergeable, best: bestIdx});
    }
  }

  tb.innerHTML = state.items.map((it, i) => {
    const g = groupInfo.get(i);
    let badge = '';
    if(g && g.mergeable){
      badge = `<span class="grouptag">${g.count} 个版本${i === g.best ? ' · 推荐' : ''}</span>`;
    }
    return `
    <tr>
      <td><input type="checkbox" data-i="${i}" ${state.selected.has(i)?'checked':''}></td>
      <td class="name" title="${esc(it.path || it.name)}">${highlight(it.path || it.name)}${badge}</td>
      <td class="size">${fmt(it.size)}</td>
    </tr>`;
  }).join('');

  tb.querySelectorAll('input[type=checkbox]').forEach(cb => {
    cb.onchange = () => {
      const i = +cb.dataset.i;
      cb.checked ? state.selected.add(i) : state.selected.delete(i);
      refreshSum();
    };
  });
  refreshSum();
}

function refreshSum(){
  let n = 0, sum = 0;
  for(const i of state.selected){
    const it = state.items[i];
    if(!it) continue;
    n++; sum += it.size || 0;
  }
  $('#cnt').textContent = n;
  $('#sum').textContent = fmt(sum);
  $('#btnPush').disabled = n === 0;
}

function log(text, cls){
  const el = $('#log');
  const line = document.createElement('div');
  if(cls) line.className = 'l-' + cls;
  line.textContent = text;
  el.appendChild(line);
  el.scrollTop = el.scrollHeight;
}

/* ---------- 解析 ---------- */
async function parseShare(){
  const url = $('#url').value.trim();
  if(!url){ alert('先粘贴分享链接'); return; }
  $('#btnParse').disabled = true;
  $('#log').innerHTML = '';
  log('解析中…', 'dim');
  try{
    const r = await fetch('/api/parse', {
      method:'POST', headers:{'Content-Type':'application/json'},
      body: JSON.stringify({url})
    });
    const d = await r.json();
    if(!d.ok){ log(d.error, 'err'); return; }
    state.pwd_id = d.pwd_id;
    state.stoken = d.stoken;
    state.items = d.items || [];
    state.selected.clear();
    if(d.save_path) $('#savePath').value = d.save_path;
    if(d.strategy) $('#strategy').value = d.strategy;
    log(`解析到 ${state.items.length} 个文件`, 'ok');
    const groups = groupByDir(state.items);
    for(const [dir, idxs] of groups){
      const names = idxs.map(i => state.items[i].name);
      if(idxs.length > 1 && !names.some(n => EPISODE_RE.test(n))){
        log(`「${dir || '根目录'}」有 ${idxs.length} 个版本，可用「智能勾选」只留一个`, 'dim');
      }
    }
    render();
    if(state.items.length) smartSelect();
  }catch(e){
    log('请求失败: ' + e, 'err');
  }finally{
    $('#btnParse').disabled = false;
  }
}

/* ---------- 智能勾选 ---------- */
function smartSelect(){
  const strategy = $('#strategy').value;
  state.selected.clear();
  const groups = groupByDir(state.items);
  for(const [dir, idxs] of groups){
    const names = idxs.map(i => state.items[i].name);
    const hasEp = names.some(n => EPISODE_RE.test(n));
    if(hasEp || idxs.length === 1){
      idxs.forEach(i => state.selected.add(i));
      continue;
    }
    let best = idxs[0];
    for(const i of idxs){
      const a = state.items[i], b = state.items[best];
      let better = false;
      if(strategy === 'best'){
        const sa = scoreOf(a.name), sb = scoreOf(b.name);
        better = sa > sb || (sa === sb && a.size > b.size);
      }else if(strategy === 'small'){
        better = a.size < b.size;
      }else{
        better = a.size > b.size;
      }
      if(better) best = i;
    }
    state.selected.add(best);
  }
  render();
  log(`已按「${$('#strategy').selectedOptions[0].text}」勾选 ${state.selected.size} 项`, 'dim');
}

/* ---------- 推送 ---------- */
async function push(){
  const items = [...state.selected].map(i => state.items[i]);
  if(!items.length) return;
  $('#btnPush').disabled = true;
  log('—— 开始推送 ——', 'dim');
  try{
    const resp = await fetch('/api/push', {
      method:'POST', headers:{'Content-Type':'application/json'},
      body: JSON.stringify({
        pwd_id: state.pwd_id, stoken: state.stoken,
        save_path: $('#savePath').value.trim(),
        subdir: $('#subdir').value.trim(),
        items: items.map(x => ({fid:x.fid, token:x.token, name:x.name,
                                size:x.size, dir:x.dir}))
      })
    });
    const reader = resp.body.getReader();
    const dec = new TextDecoder();
    let buf = '';
    while(true){
      const {done, value} = await reader.read();
      if(done) break;
      buf += dec.decode(value, {stream:true});
      const parts = buf.split('\n\n');
      buf = parts.pop();
      for(const p of parts){
        if(!p.startsWith('data: ')) continue;
        let d;
        try{ d = JSON.parse(p.slice(6)); }catch(e){ continue; }
        if(d.evt === 'done') log(`✓ ${d.msg}`, 'ok');
        else if(d.evt === 'error') log(`✗ ${d.msg}`, 'err');
        else if(d.evt === 'warn') log(`! ${d.msg}`, 'warn');
        else if(d.evt === 'finish'){ log(d.msg, 'ok'); }
        else log(d.msg, 'dim');
      }
    }
  }catch(e){
    log('推送中断: ' + e, 'err');
  }finally{
    $('#btnPush').disabled = state.selected.size === 0;
  }
}

/* ---------- 设置 ---------- */
async function loadConfig(){
  try{
    const d = await (await fetch('/api/config')).json();
    if(!d.ok) return;
    const c = d.config;
    $('#cfgCookie').value = c.quark_cookie || '';
    $('#cfgAriaRpc').value = c.aria2_rpc || '';
    $('#cfgAriaSecret').value = c.aria2_secret || '';
    $('#cfgAriaDir').value = c.aria2_dir || '';
    $('#cfgAriaThreads').value = c.aria2_threads || 16;
    $('#cfgSavePath').value = c.save_path || '';
    $('#cfgStrategy').value = c.pick_strategy || 'best';
    $('#cfgDelete').checked = !!c.delete_after_push;
    $('#savePath').value = c.save_path || '';
    $('#strategy').value = c.pick_strategy || 'best';
    const dl = (c.aria2_dir || '/downloads').replace(/\/+$/, '');
    $('#subdirHint').textContent =
      `留空则下载到 ${dl}；填入如 AAA，则下载到 ${dl}/AAA`;
  }catch(e){}
}

async function saveConfig(){
  const body = {
    quark_cookie: $('#cfgCookie').value.trim(),
    aria2_rpc: $('#cfgAriaRpc').value.trim(),
    aria2_secret: $('#cfgAriaSecret').value.trim(),
    aria2_dir: $('#cfgAriaDir').value.trim(),
    aria2_threads: parseInt($('#cfgAriaThreads').value, 10) || 16,
    save_path: $('#cfgSavePath').value.trim(),
    pick_strategy: $('#cfgStrategy').value,
    delete_after_push: $('#cfgDelete').checked,
  };
  const d = await (await fetch('/api/config', {
    method:'POST', headers:{'Content-Type':'application/json'},
    body: JSON.stringify(body)
  })).json();
  const el = $('#stSave');
  el.textContent = d.ok ? '已保存' : '保存失败';
  el.className = 'status ' + (d.ok ? 'ok' : 'err');
  if(d.ok){
    $('#savePath').value = body.save_path;
    $('#strategy').value = body.pick_strategy;
  }
}

async function checkQuark(){
  const el = $('#stQuark');
  el.textContent = '校验中…'; el.className = 'status';
  const d = await (await fetch('/api/check/quark', {
    method:'POST', headers:{'Content-Type':'application/json'},
    body: JSON.stringify({cookie: $('#cfgCookie').value.trim()})
  })).json();
  if(d.ok){
    const cap = d.total ? ` · ${(d.used/1024**3).toFixed(1)}/${(d.total/1024**3).toFixed(0)} GB` : '';
    el.textContent = `有效 · ${d.nickname} · ${d.member}${cap}`;
    el.className = 'status ok';
  }else{
    el.textContent = d.error;
    el.className = 'status err';
  }
}

async function checkAria2(){
  const el = $('#stAria');
  el.textContent = '测试中…'; el.className = 'status';
  const d = await (await fetch('/api/check/aria2', {
    method:'POST', headers:{'Content-Type':'application/json'},
    body: JSON.stringify({
      aria2_rpc: $('#cfgAriaRpc').value.trim(),
      aria2_secret: $('#cfgAriaSecret').value.trim(),
      aria2_dir: $('#cfgAriaDir').value.trim(),
    })
  })).json();
  if(d.ok){
    el.textContent = `已连接 · v${d.version} · 活动 ${d.active} / 等待 ${d.waiting} · 全局上限 ${d.max_conn} 连接`;
    el.className = 'status ok';
  }else{
    el.textContent = d.error;
    el.className = 'status err';
  }
}

/* ---------- 事件绑定 ---------- */
$('#btnParse').onclick = parseShare;
$('#url').addEventListener('keydown', e => { if(e.key === 'Enter') parseShare(); });
$('#btnPush').onclick = push;
$('#btnSmart').onclick = smartSelect;
$('#btnClear').onclick = () => { state.selected.clear(); render(); };
$('#strategy').onchange = () => { if(state.items.length) smartSelect(); };
$('#chkAll').onchange = e => {
  state.selected.clear();
  if(e.target.checked) state.items.forEach((_, i) => state.selected.add(i));
  render();
};
$('#btnSaveCfg').onclick = saveConfig;
$('#btnCheckQuark').onclick = checkQuark;
$('#btnCheckAria').onclick = checkAria2;

document.querySelectorAll('.tabs button').forEach(btn => {
  btn.onclick = () => {
    document.querySelectorAll('.tabs button').forEach(b => b.classList.remove('on'));
    btn.classList.add('on');
    const tab = btn.dataset.tab;
    $('#tab-main').classList.toggle('hidden', tab !== 'main');
    $('#tab-settings').classList.toggle('hidden', tab !== 'settings');
  };
});

(async () => {
  await loadConfig();
  try{
    const d = await (await fetch('/api/config')).json();
    const c = d.config || {};
    if(c.quark_cookie){
      $('#acct').textContent = '已配置 Cookie';
    }else{
      $('#acct').textContent = '还没有配置 Cookie，请先去「设置」';
    }
  }catch(e){}
})();
</script>
</body>
</html>
"""


if __name__ == "__main__":
    cfgdir = os.path.dirname(CONFIG_PATH)
    if cfgdir:
        os.makedirs(cfgdir, exist_ok=True)
    if not os.path.exists(CONFIG_PATH):
        save_config(dict(DEFAULT_CONFIG))
        print(f"[init] created {CONFIG_PATH}")
    app.run(host="0.0.0.0", port=int(os.environ.get("PORT", "5010")),
            threaded=True)
