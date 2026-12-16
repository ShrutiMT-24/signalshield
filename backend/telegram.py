"""Optional phone alerts via a Telegram bot: Approve / Send corrected / Skip buttons (long polling, no public URL)."""
from __future__ import annotations

import asyncio
import html

import httpx

from .config import ENV


class Telegram:
    def __init__(self, engine):
        self.engine = engine
        self.enabled = bool(ENV.telegram_token and ENV.telegram_chat_id)
        self.base = f"https://api.telegram.org/bot{ENV.telegram_token}"
        self.client = httpx.AsyncClient(timeout=35)
        self.msg_ids: dict[str, int] = {}
        self.last_error: str | None = None

    async def _call(self, method: str, **payload):
        try:
            r = await self.client.post(f"{self.base}/{method}", json=payload)
            d = r.json()
            if not d.get("ok"):
                self.last_error = str(d)[:200]
            return d.get("result")
        except Exception as e:
            self.last_error = f"{type(e).__name__}: {e}"
            return None

    async def notify(self, rec: dict) -> None:
        if not self.enabled:
            return
        a, d = rec["alert"], rec["decision"]
        icon = {"ASK": "🟠 HELD", "BLOCK": "🔴 BLOCKED", "ALLOW": "🟢 SENT"}[d["verdict"]]
        text = f"<b>{icon}: {a['side'].upper()} {a['qty']} {html.escape(a['symbol'])}</b>\n\n{html.escape(rec['explanation'])}"
        kb = None
        if d["verdict"] == "ASK":
            kb = {"inline_keyboard": [[{"text": ("✅ " if o["key"] == d["recommended"] else "") + o["label"][:60],
                                        "callback_data": f"{a['id']}:{o['key']}"}] for o in d["options"]]}
        res = await self._call("sendMessage", chat_id=ENV.telegram_chat_id, text=text, parse_mode="HTML",
                               **({"reply_markup": kb} if kb else {}))
        if res:
            self.msg_ids[a["id"]] = res["message_id"]

    async def resolved(self, rec: dict) -> None:
        mid = self.msg_ids.pop(rec["alert"]["id"], None)
        if not self.enabled or not mid:
            return
        act = rec.get("action", {})
        await self._call("editMessageReplyMarkup", chat_id=ENV.telegram_chat_id, message_id=mid,
                         reply_markup={"inline_keyboard": []})
        await self._call("sendMessage", chat_id=ENV.telegram_chat_id, reply_to_message_id=mid,
                         text=f"Done: {act.get('summary', act.get('choice'))} (via {act.get('via')})")

    async def poll(self) -> None:
        if not self.enabled:
            return
        offset = 0
        while True:
            res = await self._call("getUpdates", offset=offset, timeout=30, allowed_updates=["callback_query"])
            for u in res or []:
                offset = u["update_id"] + 1
                cq = u.get("callback_query")
                if not cq or str(cq.get("message", {}).get("chat", {}).get("id")) != str(ENV.telegram_chat_id):
                    continue
                aid, _, choice = cq.get("data", "").partition(":")
                ok, msg = await self.engine.resolve(aid, choice, via="telegram")
                await self._call("answerCallbackQuery", callback_query_id=cq["id"], text=msg[:190])
            if res is None:
                await asyncio.sleep(5)
