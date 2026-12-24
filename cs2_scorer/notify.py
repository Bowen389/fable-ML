"""Zero-dependency notification helper reusing fable-ML secrets (TG / ServerChan / Webhook)."""
import json
import os
import urllib.parse
import urllib.request


def _post_json(url, payload, timeout=20):
    data = json.dumps(payload, ensure_ascii=False).encode("utf-8")
    req = urllib.request.Request(url, data=data, headers={"Content-Type": "application/json"}, method="POST")
    with urllib.request.urlopen(req, timeout=timeout) as resp:
        return resp.status


def _post_form(url, payload, timeout=20):
    data = urllib.parse.urlencode(payload).encode("utf-8")
    req = urllib.request.Request(url, data=data, headers={"Content-Type": "application/x-www-form-urlencoded"}, method="POST")
    with urllib.request.urlopen(req, timeout=timeout) as resp:
        return resp.status


def send_notification(title, text, md=None):
    """Send notifications to any configured fable-ML secret channel; silently skip if none set."""
    sent = []
    tg_token = os.environ.get("TG_BOT_TOKEN", "").strip()
    tg_chat = os.environ.get("TG_CHAT_ID", "").strip()
    if tg_token and tg_chat:
        try:
            code = _post_json(
                f"https://api.telegram.org/bot{tg_token}/sendMessage",
                {"chat_id": tg_chat, "text": f"{title}\n{text}"[:4000], "disable_web_page_preview": True},
            )
            sent.append(f"telegram:{code}")
        except Exception as e:
            sent.append(f"telegram:err {e}")

    sc_key = os.environ.get("SERVERCHAN_KEY", "").strip()
    if sc_key:
        try:
            code = _post_form(
                f"https://sctapi.ftqq.com/{sc_key}.send",
                {"title": title[:32], "desp": (md or text)[:20000]},
            )
            sent.append(f"serverchan:{code}")
        except Exception as e:
            sent.append(f"serverchan:err {e}")

    hook = os.environ.get("WEBHOOK_URL", "").strip()
    if hook:
        try:
            if "qyapi.weixin.qq.com" in hook:
                payload = {"msgtype": "text", "text": {"content": f"{title}\n{text}"[:2000]}}
            elif "open.feishu.cn" in hook or "open.larksuite.com" in hook:
                payload = {"msg_type": "text", "content": {"text": f"{title}\n{text}"}}
            elif "oapi.dingtalk.com" in hook:
                payload = {"msgtype": "text", "text": {"content": f"{title}\n{text}"}}
            else:
                payload = {"title": title, "text": text}
            code = _post_json(hook, payload)
            sent.append(f"webhook:{code}")
        except Exception as e:
            sent.append(f"webhook:err {e}")

    return sent
