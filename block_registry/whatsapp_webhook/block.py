"""WhatsApp for a product: messages come in checked and taken apart, and texts and templates go out.

The whole code is in ``kwhatsapp/`` beside this file. The operator gives one number's settings, each an environment
variable: WHATSAPP_PHONE_NUMBER_ID, WHATSAPP_ACCESS_TOKEN, WHATSAPP_APP_SECRET, WHATSAPP_VERIFY_TOKEN and
WHATSAPP_API_VERSION. Without them it says which is missing. It does not judge what a person means: the product does.

    wa = WhatsApp.from_env()                                             # keeps what has come in DATA_DIR/whatsapp.db
    wa.handshake(dict(request.query_params))                             # GET: send the answer back as plain text
    news = wa.receive(request.headers, raw_body, then=save_order)        # POST: marked as seen once save_order has returned
    for m in news.messages: print(m.sender, m.text, m.media)
    wa.send_text(news.messages[0].sender, "We have your order.")         # within 24 hours of the person's last message
    wa.send_template("+15550100", "order_ready", "en", ["No. 41"])       # at any time

By name it takes two calls, since a message counts as seen only when the product has it: ``run(action="receive", headers=...,
body=...)`` gives what is new with a ``receipt`` and marks nothing; save it, then ``run(action="saved", receipt=...)``, and only
then answer the service with 200. What was not saved comes again.

A wrong call raises ``Refused``, a missing setting ``NotSetUp``; ``NotSent`` says nothing went out, ``OutcomeUnknown`` that
nobody can tell. The calls wait for the service: from async code, run them in a thread.
"""

from __future__ import annotations

import sys
from pathlib import Path
from typing import Any

_HERE = str(Path(__file__).resolve().parent)
if _HERE not in sys.path:
    sys.path.insert(0, _HERE)

from kwhatsapp import (
    ACTIONS,
    Delivery,
    NotAuthentic,
    NotSent,
    NotSetUp,
    OutcomeUnknown,
    Refused,
    Settings,
    WhatsApp,
    WhatsAppError,
    act,
    gather,
)

__all__ = ["ACTIONS", "Delivery", "NotAuthentic", "NotSent", "NotSetUp", "OutcomeUnknown", "Refused", "Settings", "WhatsApp",
           "WhatsAppError", "act", "run"]


def run(**kwargs: Any) -> dict[str, Any]:
    """One action on the number the environment names: ``run(action="window", to="+15550100")``. What a request sent goes in
    ``input``; what stands beside it is the product's word, and where the two differ the call is refused."""
    opened: list[WhatsApp] = []

    def number() -> WhatsApp:
        opened.append(WhatsApp.from_env())
        return opened[0]

    try:
        action, given = gather(kwargs.pop("input", None), kwargs)
        return act(number, action, given)
    except Refused as error:
        return {"status": error.status, "reason": str(error), "sent": error.sent}
    finally:
        for whatsapp in opened:
            whatsapp.close()
