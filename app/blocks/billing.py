"""Billing Block - usage and purchase ledger, with Stripe where a key is set"""
import copy
import hashlib
import os
from app.core.universal_base import UniversalBlock
from typing import Dict, Any, Optional
from datetime import datetime, timezone
from decimal import Decimal
from app.core.http_errors import error_kind
from app.core.http_errors import UNAVAILABLE

RATE_SHAPE = '{"price": "0.002", "currency": "USD", "per_tokens": 1000}'


class BillingBlock(UniversalBlock):
    """Usage and purchases per customer, kept in a file under DATA_DIR; customers and subscriptions at Stripe."""
    name = "billing"
    version = "1.1.0"
    description = (
        "Counts each customer's requests and tokens by day and knows which blocks she bought, in a file under DATA_DIR. Prices, "
        "plan and limits are the program's, beside the input or in the config: without a rate it names no price. Stripe customers, "
        "subscriptions and invoices need STRIPE_SECRET_KEY. It changes no plan and acts on no webhook event."
    )
    requires = ["config", "auth"]
    layer = 5  # Integration layer
    tags = ["billing", "usage", "integration"]
    default_config = {
        "stripe_key": None,
        "free_tier_requests": 1000,
        "pro_tier_requests": 50000,
        "rates": {},
    }
    keeps = ("_purchases", "_usage")

    ui_schema = {
        'input': {'type': 'json', 'accept': None, 'placeholder': 'JSON payload for the selected action', 'multiline': True},
        'output': {'type': 'json', 'fields': [{'name': 'result', 'type': 'json', 'label': 'Result'}]},
        'params': [{'name': 'action', 'type': 'select', 'label': 'Action', 'options': ['record_usage', 'check_quota', 'record_purchase', 'check_purchase', 'create_customer', 'create_subscription', 'get_invoice', 'upgrade', 'webhook'], 'default': 'record_usage'}],
        'quick_actions': [],
    }
    
    PLANS = {
        "free": {
            "price": 0,
            "requests": 1000,
            "blocks": ["chat", "vector", "storage"],
            "stripe_price_id": None
        },
        "pro": {
            "price": 2900,  # $29
            "requests": 50000,
            "blocks": ["*"],
            "stripe_price_id": "price_pro_monthly"
        },
        "enterprise": {
            "price": None,
            "requests": None,  # no limit
            "blocks": ["*"],
            "custom": True
        }
    }
    
    def __init__(self, hal_block=None, config: Dict[str, Any] = None):
        super().__init__(hal_block, config)
        self.stripe_key = (config or {}).get("stripe_secret_key") or (config or {}).get("stripe_key") or os.environ.get("STRIPE_SECRET_KEY")
        self.stripe = None
        self.webhook_secret = (config or {}).get("stripe_webhook_secret") or os.environ.get("STRIPE_WEBHOOK_SECRET")
        # Ledgers by the digest of api_key or user_id: purchased block ids, and
        # what was used on each day.
        self._purchases: Dict[str, set] = {}
        self._usage: Dict[str, Dict[str, Dict[str, Any]]] = {}
        
        if self.stripe_key:
            try:
                import stripe
                stripe.api_key = self.stripe_key
                self.stripe = stripe
            except ImportError:
                print("   ⚠️  stripe not installed: pip install stripe")
            except Exception as e:
                print(f"   ⚠️  Stripe init failed: {e}")

    async def process(self, input_data: Dict, params: Dict = None) -> Dict:
        params = params or {}
        inside = input_data if isinstance(input_data, dict) else {}
        for field in self.PROGRAMS_OWN:
            if inside.get(field) is not None and params.get(field) is None:
                return {"error": f"{field} is the program's to say, beside the input or in the config, not the request's"}
        names = [str(params[field]).strip() for field in self.OWNER if params.get(field) is not None]
        for field in self.OWNER if names else ():
            if inside.get(field) is not None and str(inside[field]).strip() not in names:
                return {"error": f"the program says who the customer is; {field} in the request names another"}
        input_data = {**inside, **{k: v for k, v in params.items() if v is not None}}
        action = input_data.get("action")
        if action == "record_usage":
            return await self._record_usage(input_data, params)
        elif action == "check_quota":
            return await self._check_quota(input_data, params)
        elif action == "record_purchase":
            return await self._record_purchase(input_data)
        elif action == "check_purchase":
            return await self._check_purchase(input_data)
        elif action == "create_customer":
            return await self._create_customer(input_data)
        elif action == "create_subscription":
            return await self._create_subscription(input_data)
        elif action == "get_invoice":
            return await self._get_invoice(input_data)
        elif action == "upgrade":
            return await self._upgrade_plan(input_data)
        elif action == "webhook":
            return await self._handle_webhook(input_data)
        return {"error": "Unknown action"}
    
    # What a request may not say about itself: what it costs, and what it has paid for.
    PROGRAMS_OWN = ("rates", "plan", "free_tier_requests", "pro_tier_requests")

    # Two names of one thing: whose account it is.
    OWNER = ("api_key", "user_id")

    @staticmethod
    def _owner(data: Dict) -> str:
        """The customer, as the ledger knows her: a digest, since an API key is not written down."""
        owner = str(data.get("api_key") or data.get("user_id") or "").strip()
        return hashlib.sha256(owner.encode("utf-8")).hexdigest() if owner else ""

    async def _record_purchase(self, data: Dict) -> Dict:
        """Record a verified purchase of a block by an owner."""
        owner, block_id = self._owner(data), str(data.get("block_id") or "").strip()
        if not owner or not block_id:
            return {"recorded": False, "error": "api_key/user_id and block_id required"}
        self._purchases.setdefault(owner, set()).add(block_id)
        return {"recorded": True, "owner": data.get("api_key") or data.get("user_id"), "block_id": block_id}

    async def _check_purchase(self, data: Dict) -> Dict:
        """Whether the owner has a recorded purchase of the block."""
        owner, block_id = self._owner(data), str(data.get("block_id") or "").strip()
        if not owner or not block_id:
            return {"purchased": False, "error": "api_key/user_id and block_id required"}
        return {"purchased": block_id in self._purchases.get(owner, set()),
                "owner": data.get("api_key") or data.get("user_id"), "block_id": block_id}

    async def _record_usage(self, data: Dict, params: Dict) -> Dict:
        """Count one request of a customer, and what it costs where the program set a rate."""
        owner = self._owner(data)
        if not owner:
            return {"recorded": False, "error": "api_key or user_id required"}
        tokens = data.get("tokens", 0)
        if isinstance(tokens, bool) or not isinstance(tokens, (int, float)) or not 0 <= tokens < float("inf"):
            return {"recorded": False, "error": "tokens must be a number, zero or more"}
        cost = self._cost(data.get("block"), tokens, params)
        day = self._today()
        usage = self._usage.setdefault(owner, {}).setdefault(day, {"requests": 0, "tokens": 0, "cost": {}, "without_a_rate": 0})
        usage["requests"] += 1
        usage["tokens"] += tokens
        if cost is None:
            usage["without_a_rate"] += 1
        else:
            usage["cost"][cost["currency"]] = str(Decimal(usage["cost"].get(cost["currency"], "0")) + Decimal(cost["amount"]))
        answer = {"recorded": True, "day": day, "cost": cost, "today": copy.deepcopy(usage)}
        if cost is None:
            answer["note"] = f"no price: the program set no rate for {data.get('block')!r}. Name it in rates, as {RATE_SHAPE}"
        # Report to Stripe if configured
        if self.stripe and data.get("stripe_subscription_item"):
            try:
                self.stripe.SubscriptionItem.create_usage_record(
                    data["stripe_subscription_item"],
                    quantity=1,
                    timestamp=int(datetime.now().timestamp())
                )
                answer["reported_to_stripe"] = True
            except Exception as e:
                answer.update(reported_to_stripe=False, stripe_error=type(e).__name__)
        return answer

    async def _check_quota(self, data: Dict, params: Dict) -> Dict:
        """What is left of today's requests, by the plan the program names."""
        owner = self._owner(data)
        if not owner:
            return {"error": "api_key or user_id required"}
        plan = str(params.get("plan") or "free")
        if plan not in self.PLANS:
            return {"error": f"unknown plan: {plan}; known: {', '.join(self.PLANS)}"}
        said = params.get(f"{plan}_tier_requests")
        limit = said if said is not None else self.config.get(f"{plan}_tier_requests")
        day = self._today()
        used = self._usage.get(owner, {}).get(day, {}).get("requests", 0)
        if limit is None:
            return {"plan": plan, "day": day, "limit": None, "used": used, "remaining": None, "percent_used": None,
                    "exceeded": False, "upgrade_recommended": False}
        limit = int(limit)
        percent_used = used / limit * 100 if limit > 0 else 100.0
        return {
            "plan": plan,
            "day": day,
            "limit": limit,
            "used": used,
            "remaining": max(0, limit - used),
            "percent_used": round(percent_used, 2),
            "exceeded": used >= limit,
            "upgrade_recommended": percent_used > 80
        }

    @staticmethod
    def _today() -> str:
        return datetime.now(timezone.utc).strftime("%Y-%m-%d")

    def _cost(self, block: Any, tokens: Any, params: Dict) -> Optional[Dict[str, str]]:
        """The price by the program's own rate for this block, or None: a price without a source is not made up."""
        rates = params.get("rates") or self.config.get("rates") or {}
        rate = rates.get(str(block)) if isinstance(rates, dict) else None
        if rate is None:
            return None
        try:
            price, per, currency = Decimal(str(rate["price"])), Decimal(str(rate["per_tokens"])), str(rate["currency"]).upper()
            if not price.is_finite() or price < 0 or not per > 0 or not currency:
                raise ValueError
        except (KeyError, TypeError, ValueError, ArithmeticError):
            raise ValueError(f"the rate of {block!r} must be {RATE_SHAPE}") from None
        return {"amount": str(price * Decimal(str(tokens)) / per), "currency": currency, "rate": f"{price} {currency} per {per} tokens"}

    async def _create_customer(self, data: Dict) -> Dict:
        """Create Stripe customer"""
        if not self.stripe:
            return {"error": "Stripe not configured", "error_kind": UNAVAILABLE}
        
        try:
            customer = self.stripe.Customer.create(
                email=data.get("email"),
                name=data.get("name"),
                metadata={
                    "user_id": data.get("user_id"),
                    "api_key": data.get("api_key")
                }
            )
            
            return {
                "created": True,
                "customer_id": customer.id,
                "email": customer.email
            }
            
        except Exception as e:
            return {"error": f"Customer creation failed: {str(e)}"}
    
    async def _create_subscription(self, data: Dict) -> Dict:
        """Create Stripe subscription"""
        if not self.stripe:
            return {"error": "Stripe not configured", "error_kind": UNAVAILABLE}
        
        try:
            customer_id = data.get("customer_id")
            plan = data.get("plan", "pro")
            
            plan_config = self.PLANS.get(plan)
            if not plan_config or not plan_config.get("stripe_price_id"):
                return {"error": f"Plan {plan} not available for Stripe subscription"}
            
            # Create subscription
            subscription = self.stripe.Subscription.create(
                customer=customer_id,
                items=[{"price": plan_config["stripe_price_id"]}],
                payment_behavior="default_incomplete",
                expand=["latest_invoice.payment_intent"]
            )
            
            return {
                "subscription_id": subscription.id,
                "client_secret": subscription.latest_invoice.payment_intent.client_secret,
                "status": subscription.status,
                "plan": plan
            }
            
        except Exception as e:
            return {"error": f"Subscription creation failed: {str(e)}"}
    
    async def _get_invoice(self, data: Dict) -> Dict:
        """Get invoices for customer"""
        if not self.stripe:
            return {"error": "Stripe not configured", "error_kind": UNAVAILABLE}
        
        try:
            customer_id = data.get("customer_id")
            
            invoices = self.stripe.Invoice.list(
                customer=customer_id,
                limit=10
            )
            
            return {
                "invoices": [
                    {
                        "id": inv.id,
                        "amount": inv.amount_due,  # in the currency's smallest unit
                        "currency": inv.currency,
                        "status": inv.status,
                        "date": inv.created
                    }
                    for inv in invoices.data
                ],
                "more": bool(getattr(invoices, "has_more", False)),
            }
            
        except Exception as e:
            return {"error": str(e), "error_kind": error_kind(e)}
    
    async def _upgrade_plan(self, data: Dict) -> Dict:
        """Upgrade user plan"""
        api_key = data.get("api_key")
        new_plan = data.get("plan")

        # Plan upgrades are not implemented; a caller must use
        # create_subscription to set up Stripe billing instead.
        return {
            "upgraded": False,
            "plan": new_plan,
            "error": (
                "plan upgrade is not implemented — use create_subscription "
                "to set up Stripe billing"
            ),
        }
    
    async def _handle_webhook(self, data: Dict) -> Dict:
        """Handle Stripe webhook"""
        payload = data.get("payload")
        sig_header = data.get("signature")
        
        if not self.stripe or not self.webhook_secret:
            return {"error": "Webhook handling not configured", "error_kind": UNAVAILABLE}
        
        try:
            event = self.stripe.Webhook.construct_event(
                payload, sig_header, self.webhook_secret
            )
        except Exception as e:
            return {"error": f"Webhook error: {str(e)}"}

        event_type = event["type"]
        # Honest handling: an event type with no implemented action is
        # reported as NOT handled; it never claims handled while doing
        # nothing.
        if event_type == "invoice.payment_succeeded":
            return {
                "handled": False,
                "type": event_type,
                "note": (
                    "payment_succeeded is not implemented — subscription "
                    "status is managed via create_subscription"
                ),
            }
        if event_type == "customer.subscription.deleted":
            return {
                "handled": False,
                "type": event_type,
                "note": "subscription.deleted downgrade is not implemented",
            }
        return {
            "handled": False,
            "type": event_type,
            "note": "unhandled event type",
        }
    
    def health(self) -> Dict:
        h = {"name": self.name, "version": self.version}
        h["stripe_connected"] = self.stripe is not None
        h["plans"] = list(self.PLANS.keys())
        h["webhook_configured"] = self.webhook_secret is not None
        return h
