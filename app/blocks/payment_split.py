"""Payment Split Block - Revenue sharing for Block Store

Works out what the platform, the creator and a referrer get of a sale, and keeps
the creators, sales, balances and payouts asked for from call to call. It moves
no money: a payout is written down as pending for the product to pay.
"""

from app.core.product_says import number
from app.core.said import only_what_is_said
from app.core.universal_base import UniversalBlock
from typing import Dict, Any, List, Optional
from datetime import datetime, timedelta
from enum import Enum
import hashlib
from app.core.http_errors import UNAVAILABLE


class PayoutStatus(Enum):
    PENDING = "pending"
    PROCESSING = "processing"
    COMPLETED = "completed"
    FAILED = "failed"
    HELD = "held"  # Disputed/on hold


class PaymentSplitBlock(UniversalBlock):
    """
    Revenue sharing for Block Store.
    Splits sales between platform, creator and referrer, and keeps the ledger.
    """
    name = "payment_split"
    version = "1.0.0"
    description = (
        "Splits a sale in whole cents between the platform, the block's creator and a referrer, and keeps creators, sales, "
        "earnings, balances and payouts asked for from call to call. The fee, the bonus, the hold period and the minimum payout "
        "are the product's, beside the input or in the config. It moves no money: a payout stays pending until the product pays it."
    )
    requires = ["billing", "team", "database"]
    layer = 5
    tags = ["store", "payments", "marketplace", "revenue"]
    
    default_config = {
        "platform_fee_percent": 20,  # Platform takes 20%
        "referral_bonus_percent": 5,
        "minimum_payout_cents": 5000,  # $50 minimum
        "hold_period_days": 14,  # Hold earnings for refunds
    }
    #: The product's terms, beside the input or in the config. A request that says another is refused.
    call_config_keys = ("platform_fee_percent", "referral_bonus_percent", "minimum_payout_cents", "hold_period_days")
    keeps = ("creators", "transactions", "payouts", "balances", "earnings")

    ui_schema = {
        'input': {'type': 'json', 'accept': None, 'placeholder': 'JSON payload for the selected action', 'multiline': True},
        'output': {'type': 'json', 'fields': [{'name': 'result', 'type': 'json', 'label': 'Result'}]},
        'params': [{'name': 'action', 'type': 'select', 'label': 'Action', 'options': ['calculate_split', 'process_sale', 'process_payout', 'register_creator', 'update_creator', 'revenue_report', 'creator_dashboard', 'transfer_ownership', 'get_transaction', 'list_transactions', 'hold_funds', 'release_hold'], 'default': 'calculate_split'}],
        'quick_actions': [],
    }
    
    def __init__(self, hal_block=None, config: Dict = None):
        super().__init__(hal_block, config)
        self.creators: Dict[str, Dict] = {}  # creator_id -> creator info
        self.transactions: List[Dict] = []  # All marketplace transactions
        self.payouts: Dict[str, List[Dict]] = {}  # creator_id -> payouts
        self.balances: Dict[str, int] = {}  # creator_id -> balance in cents
        self.earnings: Dict[str, Dict] = {}  # creator_id -> earnings by period
        
    def _terms(self, data: Dict) -> Dict[str, Any]:
        """The product's terms for this call: from the config, or beside the input."""
        terms = {}
        for name in self.call_config_keys:
            value = number(self.config[name], name)
            if data.get(name) is not None and number(data[name], name) != value:
                raise ValueError(f"{name} is the product's to set and is {value}; it is not the request's to change")
            if value < 0:
                raise ValueError(f"{name} must not be negative")
            terms[name] = value
        if terms["platform_fee_percent"] + terms["referral_bonus_percent"] > 100:
            raise ValueError("platform_fee_percent and referral_bonus_percent are together more than 100")
        return terms

    @staticmethod
    def _cents(value: Any, name: str = "amount_cents") -> int:
        cents = number(value, name)
        if cents != int(cents) or cents <= 0:
            raise ValueError(f"{name} is a whole number of cents above 0, not {value}")
        return int(cents)

    @only_what_is_said
    async def process(self, input_data: Dict, params: Dict = None) -> Dict:
        """Execute payment split actions"""
        params = params or {}
        action = params.get("action") or input_data.get("action")
        # what stands beside the input is said as well; a term of the product is read from the config, where the base puts it
        beside = {k: v for k, v in params.items() if v is not None and k != "input" and k not in self.call_config_keys}
        input_data = {**input_data, **beside}
        
        actions = {
            "calculate_split": self._calculate_split,
            "process_sale": self._process_sale,
            "process_payout": self._process_payout,
            "register_creator": self._register_creator,
            "update_creator": self._update_creator,
            "revenue_report": self._revenue_report,
            "creator_dashboard": self._creator_dashboard,
            "transfer_ownership": self._transfer_ownership,
            "get_transaction": self._get_transaction,
            "list_transactions": self._list_transactions,
            "hold_funds": self._hold_funds,
            "release_hold": self._release_hold
        }
        
        if action in actions:
            try:
                return await actions[action](input_data)
            except ValueError as said:
                return {"status": "error", "error": str(said)}

        return {"error": f"Unknown action: {action}", "available": list(actions.keys())}
        
    async def _calculate_split(self, data: Dict) -> Dict:
        """Calculate revenue split for a transaction"""
        amount_cents = data.get("amount_cents")  # $100 = 10000
        block_creator_id = data.get("creator_id")
        referrer_id = data.get("referrer_id")
        block_id = data.get("block_id")
        
        if amount_cents is None or not block_creator_id:
            return {"error": "amount_cents and creator_id required"}
        amount_cents = self._cents(amount_cents)
        terms = self._terms(data)

        # Calculate splits
        platform_fee = int(amount_cents * terms["platform_fee_percent"] / 100)
        creator_amount = amount_cents - platform_fee
        referral_amount = 0
        
        # Apply referral bonus
        if referrer_id and referrer_id != block_creator_id:
            referral_amount = int(amount_cents * terms["referral_bonus_percent"] / 100)
            creator_amount -= referral_amount
            
        return {
            "gross_amount_cents": amount_cents,
            "gross_amount": f"${amount_cents / 100:.2f}",
            "platform_fee_cents": platform_fee,
            "platform_fee": f"${platform_fee / 100:.2f}",
            "platform_fee_percent": self.config["platform_fee_percent"],
            "creator_earns_cents": creator_amount,
            "creator_earns": f"${creator_amount / 100:.2f}",
            "referral_bonus_cents": referral_amount,
            "referral_bonus": f"${referral_amount / 100:.2f}",
            "referrer_id": referrer_id if referral_amount > 0 else None
        }
        
    async def _process_sale(self, data: Dict) -> Dict:
        """Process a marketplace sale and distribute earnings"""
        amount_cents = data.get("amount_cents")
        block_id = data.get("block_id")
        creator_id = data.get("creator_id")
        buyer_id = data.get("buyer_id")
        referrer_id = data.get("referrer_id")
        
        if amount_cents is None or not all([block_id, creator_id]):
            return {"error": "amount_cents, block_id, creator_id required"}

        # Calculate split
        split = await self._calculate_split(data)
        amount_cents = split["gross_amount_cents"]
        
        # Create transaction record
        transaction_id = f"txn_{hashlib.sha256(f'{block_id}:{buyer_id}:{datetime.utcnow()}'.encode()).hexdigest()[:16]}"
        
        transaction = {
            "id": transaction_id,
            "type": "sale",
            "block_id": block_id,
            "buyer_id": buyer_id,
            "creator_id": creator_id,
            "referrer_id": referrer_id,
            "gross_amount_cents": amount_cents,
            "platform_fee_cents": split["platform_fee_cents"],
            "creator_earnings_cents": split["creator_earns_cents"],
            "referral_amount_cents": split["referral_bonus_cents"],
            "created_at": datetime.utcnow().isoformat(),
            "status": "completed",
            "hold_until": (datetime.utcnow() + timedelta(
                days=float(self._terms(data)["hold_period_days"])
            )).isoformat(),
            "released": False
        }
        
        self.transactions.append(transaction)
        
        # Update pending balance (held until hold period)
        if creator_id not in self.balances:
            self.balances[creator_id] = 0
            
        # Track earnings by period
        period_key = datetime.utcnow().strftime("%Y-%m")
        if creator_id not in self.earnings:
            self.earnings[creator_id] = {}
        if period_key not in self.earnings[creator_id]:
            self.earnings[creator_id][period_key] = {
                "sales": 0,
                "earnings_cents": 0,
                "transactions": []
            }
            
        self.earnings[creator_id][period_key]["sales"] += 1
        self.earnings[creator_id][period_key]["earnings_cents"] += split["creator_earns_cents"]
        self.earnings[creator_id][period_key]["transactions"].append(transaction_id)
        
        # Add to referrer if applicable
        if referrer_id and split["referral_bonus_cents"] > 0:
            if referrer_id not in self.balances:
                self.balances[referrer_id] = 0
            if referrer_id not in self.earnings:
                self.earnings[referrer_id] = {}
            if period_key not in self.earnings[referrer_id]:
                self.earnings[referrer_id][period_key] = {
                    "referrals": 0,
                    "referral_earnings_cents": 0
                }
            self.earnings[referrer_id][period_key]["referrals"] += 1
            self.earnings[referrer_id][period_key]["referral_earnings_cents"] += split["referral_bonus_cents"]
        
        return {
            "transaction_id": transaction_id,
            "processed": True,
            "split": split,
            "hold_until": transaction["hold_until"]
        }
        
    async def _process_payout(self, data: Dict) -> Dict:
        """Process a payout to a creator"""
        creator_id = data.get("creator_id")
        force_amount = None if data.get("amount_cents") is None else self._cents(data["amount_cents"])  # a part of the balance
        minimum = self._terms(data)["minimum_payout_cents"]

        if creator_id not in self.creators:
            return {"error": "Creator not registered"}
            
        creator = self.creators[creator_id]
        
        # Check Stripe Connect account
        if not creator.get("stripe_account_id"):
            return {"error": "Creator has no connected payout account"}
            
        # Release held funds that are past hold period, then see what there is
        released = await self._release_available_funds(creator_id)
        available_balance = self.balances.get(creator_id, 0)

        payout_amount = force_amount or available_balance
        
        if payout_amount < minimum or payout_amount <= 0:
            return {
                "error": f"Minimum payout is ${minimum / 100:.2f}",
                "available_balance": available_balance,
                "released_from_hold": released
            }
            
        if payout_amount > available_balance:
            return {
                "error": "Insufficient balance",
                "requested": payout_amount,
                "available": available_balance, "error_kind": UNAVAILABLE}
            
        # Create payout record
        payout_id = f"payout_{hashlib.sha256(f'{creator_id}:{datetime.utcnow()}'.encode()).hexdigest()[:12]}"
        
        payout = {
            "id": payout_id,
            "creator_id": creator_id,
            "amount_cents": payout_amount,
            "amount": f"${payout_amount / 100:.2f}",
            "status": PayoutStatus.PENDING.value,
            "method": "stripe_connect",
            "destination": creator["stripe_account_id"],
            "created_at": datetime.utcnow().isoformat(),
            "completed_at": None,
            "transaction_ids": []  # Which earnings this covers
        }
        
        if creator_id not in self.payouts:
            self.payouts[creator_id] = []
        self.payouts[creator_id].append(payout)
        
        # Taken off the balance, so that it is not asked for twice
        self.balances[creator_id] -= payout_amount

        return {
            "payout_id": payout_id,
            "amount": payout["amount"],
            "status": payout["status"],
            "note": "written down, not paid: this block moves no money, the product pays it to the creator's account",
            "remaining_balance": self.balances.get(creator_id, 0)
        }
        
    async def _register_creator(self, data: Dict) -> Dict:
        """Register a new block creator"""
        user_id = data.get("user_id")
        email = data.get("email")
        stripe_account_id = data.get("stripe_account_id")
        tax_info = data.get("tax_info", {})
        
        if not user_id or not email:
            return {"error": "user_id and email required"}
        if user_id in self.creators:  # what she has earned stays
            return {"error": "Creator already registered; update_creator changes what is known of her", "creator_id": user_id}

        creator = {
            "id": user_id,
            "email": email,
            "stripe_account_id": stripe_account_id,
            "tax_info": tax_info,
            "registered_at": datetime.utcnow().isoformat(),
            "status": "active",
            "total_earnings_cents": 0,
            "total_payouts_cents": 0,
            "blocks_published": [],
            "payout_method": "stripe_connect" if stripe_account_id else "pending"
        }
        
        self.creators[user_id] = creator
        self.balances.setdefault(user_id, 0)
        
        return {
            "registered": True,
            "creator_id": user_id,
            "status": creator["status"]
        }
        
    async def _update_creator(self, data: Dict) -> Dict:
        """Update creator information"""
        creator_id = data.get("creator_id")
        
        if creator_id not in self.creators:
            return {"error": "Creator not found"}
            
        # Update allowed fields
        allowed_fields = ["email", "stripe_account_id", "tax_info", "payout_method"]
        for field in allowed_fields:
            if field in data:
                self.creators[creator_id][field] = data[field]
                
        return {
            "updated": True,
            "creator_id": creator_id
        }
        
    async def _revenue_report(self, data: Dict) -> Dict:
        """Generate revenue report for a creator"""
        creator_id = data.get("creator_id")
        start_date = data.get("start_date")
        end_date = data.get("end_date")
        
        if creator_id not in self.creators:
            return {"error": "Creator not found"}
            
        # Get transactions in date range
        creator_transactions = [
            t for t in self.transactions
            if t["creator_id"] == creator_id
            and (not start_date or t["created_at"] >= start_date)
            and (not end_date or t["created_at"] <= end_date)
        ]
        
        # Calculate totals
        total_sales = len(creator_transactions)
        total_gross = sum(t["gross_amount_cents"] for t in creator_transactions)
        total_earnings = sum(t["creator_earnings_cents"] for t in creator_transactions)
        
        # Get referral earnings
        referral_transactions = [
            t for t in self.transactions
            if t.get("referrer_id") == creator_id
            and (not start_date or t["created_at"] >= start_date)
            and (not end_date or t["created_at"] <= end_date)
        ]
        total_referral_earnings = sum(t.get("referral_amount_cents", 0) for t in referral_transactions)
        
        # Get payouts
        creator_payouts = self.payouts.get(creator_id, [])
        period_payouts = [
            p for p in creator_payouts
            if (not start_date or p["created_at"] >= start_date)
            and (not end_date or p["created_at"] <= end_date)
        ]
        total_payouts = sum(p["amount_cents"] for p in period_payouts)
        
        return {
            "creator_id": creator_id,
            "period": {
                "start": start_date,
                "end": end_date
            },
            "sales": {
                "count": total_sales,
                "gross_revenue": f"${total_gross / 100:.2f}",
                "your_earnings": f"${total_earnings / 100:.2f}"
            },
            "referrals": {
                "count": len(referral_transactions),
                "earnings": f"${total_referral_earnings / 100:.2f}"
            },
            "payouts": {
                "count": len(period_payouts),
                "total": f"${total_payouts / 100:.2f}",
                "status": "asked for; this block pays none itself"
            },
            "balance": {
                "available": f"${self.balances.get(creator_id, 0) / 100:.2f}",
                "held": f"${await self._calculate_held_balance(creator_id) / 100:.2f}"
            }
        }
        
    async def _creator_dashboard(self, data: Dict) -> Dict:
        """Get creator dashboard data"""
        creator_id = data.get("creator_id")
        
        if creator_id not in self.creators:
            return {"error": "Creator not found"}
            
        creator = self.creators[creator_id]
        
        # Lifetime stats
        all_transactions = [t for t in self.transactions if t["creator_id"] == creator_id]
        lifetime_earnings = sum(t["creator_earnings_cents"] for t in all_transactions)
        
        # Monthly breakdown
        current_month = datetime.utcnow().strftime("%Y-%m")
        month_stats = self.earnings.get(creator_id, {}).get(current_month, {
            "sales": 0,
            "earnings_cents": 0
        })
        
        # Recent transactions
        recent = sorted(
            all_transactions,
            key=lambda x: x["created_at"],
            reverse=True
        )[:5]
        
        return {
            "creator": {
                "id": creator_id,
                "status": creator["status"],
                "payout_method": creator["payout_method"]
            },
            "lifetime": {
                "total_sales": len(all_transactions),
                "total_earnings": f"${lifetime_earnings / 100:.2f}",
                "blocks_published": len(creator.get("blocks_published", []))
            },
            "this_month": {
                "sales": month_stats.get("sales", 0),
                "earnings": f"${month_stats.get('earnings_cents', 0) / 100:.2f}"
            },
            "balance": {
                "available_cents": self.balances.get(creator_id, 0),
                "available": f"${self.balances.get(creator_id, 0) / 100:.2f}",
                "next_payout_eligible": self.balances.get(creator_id, 0) >= max(1, self._terms(data)["minimum_payout_cents"])
            },
            "recent_transactions": recent
        }
        
    async def _transfer_ownership(self, data: Dict) -> Dict:
        """Transfer block ownership to another creator"""
        block_id = data.get("block_id")
        from_creator = data.get("from_creator_id")
        to_creator = data.get("to_creator_id")
        
        if not block_id or to_creator not in self.creators:
            return {"error": "New owner must be a registered creator, and the block named by block_id"}
        # Who owns a block is not written down here: each sale names its creator.
        return {
            "error": "nothing was transferred: this block keeps no owner of a block; name the new owner as creator_id in the sales to come",
            "block_id": block_id,
            "from": from_creator,
            "to": to_creator,
        }
        
    async def _get_transaction(self, data: Dict) -> Dict:
        """Get transaction details"""
        transaction_id = data.get("transaction_id")
        
        for t in self.transactions:
            if t["id"] == transaction_id:
                return {"transaction": t}
                
        return {"error": "Transaction not found"}
        
    async def _list_transactions(self, data: Dict) -> Dict:
        """List transactions for a creator"""
        creator_id = data.get("creator_id")
        block_id = data.get("block_id")
        limit = data.get("limit", 20)
        
        transactions = self.transactions
        
        if creator_id:
            transactions = [t for t in transactions if t["creator_id"] == creator_id]
        if block_id:
            transactions = [t for t in transactions if t["block_id"] == block_id]
            
        transactions = sorted(transactions, key=lambda x: x["created_at"], reverse=True)
        
        return {
            "transactions": transactions[:limit],
            "total": len(transactions)
        }
        
    async def _hold_funds(self, data: Dict) -> Dict:
        """Place funds on hold (dispute/refund)"""
        transaction_id = data.get("transaction_id")
        reason = data.get("reason", "dispute")
        
        for t in self.transactions:
            if t["id"] == transaction_id and t.get("released"):
                return {"status": "error", "error": "already released: its shares are in the balances, so nothing of it is held",
                        "transaction_id": transaction_id}
            if t["id"] == transaction_id:
                t["status"] = "held"
                t["hold_reason"] = reason
                return {"held": True, "transaction_id": transaction_id, "reason": reason}
                
        return {"error": "Transaction not found"}
        
    async def _release_hold(self, data: Dict) -> Dict:
        """Release held funds"""
        transaction_id = data.get("transaction_id")
        
        for t in self.transactions:
            if t["id"] == transaction_id:
                t["status"] = "completed"
                t["hold_reason"] = None
                return {"released": True, "transaction_id": transaction_id}
                
        return {"error": "Transaction not found"}
        
    # Helper methods
    @staticmethod
    def _shares(t: Dict) -> List[tuple]:
        """Who is owed what of a sale: the seller's share, and the referrer's bonus when there is one."""
        shares = [(t["creator_id"], t["creator_earnings_cents"])]
        if t.get("referrer_id") and t.get("referral_amount_cents", 0) > 0:
            shares.append((t["referrer_id"], t["referral_amount_cents"]))
        return shares

    async def _release_available_funds(self, creator_id: str) -> int:
        """Release the sales past their hold period in which this party has a share: every share of such a
        sale goes to its balance together, the referrer's bonus with the seller's share. What this party got."""
        now = datetime.utcnow()
        released = 0

        for t in self.transactions:
            owed = self._shares(t)
            if (any(party == creator_id for party, _ in owed) and
                not t.get("released") and
                t["status"] == "completed" and
                now >= datetime.fromisoformat(t["hold_until"])):
                for party, cents in owed:
                    self.balances[party] = self.balances.get(party, 0) + cents
                    released += cents if party == creator_id else 0
                t["released"] = True

        return released

    async def _calculate_held_balance(self, creator_id: str) -> int:
        """What this party is owed of sales still in their hold period"""
        held = 0
        now = datetime.utcnow()

        for t in self.transactions:
            if (not t.get("released") and
                t["status"] == "completed" and
                now < datetime.fromisoformat(t["hold_until"])):
                held += sum(cents for party, cents in self._shares(t) if party == creator_id)

        return held
        
    def health(self) -> Dict:
        h = {"name": self.name, "version": self.version}
        h["registered_creators"] = len(self.creators)
        h["total_transactions"] = len(self.transactions)
        h["total_payouts"] = sum(len(p) for p in self.payouts.values())
        h["platform_fee_percent"] = self.config["platform_fee_percent"]
        return h
