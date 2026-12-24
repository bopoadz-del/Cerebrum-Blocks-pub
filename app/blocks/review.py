"""Review Block - Ratings and reviews for Block Store

Community-driven quality assurance with moderation,
verified purchases, and aggregate ratings.
"""

from app.core.kept import place
from app.core.one_call import one_call
from app.core.said import only_what_is_said
from app.core.universal_base import UniversalBlock
from typing import Dict, Any, List, Optional
from datetime import datetime
import hashlib
import re


class ReviewBlock(UniversalBlock):
    """
    Ratings, reviews, and quality assurance for Block Store.
    Community-driven block vetting.
    """
    description = (
        "Ratings and reviews with moderation, kept in one file under DATA_DIR. A review needs a purchase on the billing block's ledger unless the product sets "
        "require_verified to false. Who is asking (user_id), whether they are an admin (is_admin) and the settings are the product's to say, beside the input: "
        "an is_admin or a setting that stands only in the request is refused. The spam check looks for fixed patterns and only holds a review back for a person."
    )
    name = "review"
    version = "1.0.0"
    requires = ["database", "auth", "team", "billing"]
    layer = 4
    tags = ["store", "community", "quality", "ratings"]
    
    default_config = {
        "min_reviews_for_public": 3,
        "trusted_reviewer_threshold": 10,
        "max_review_length": 5000,
        "require_verified": True,
        "auto_moderate": True,
        "flag_threshold": 3  # Flags before manual review
    }
    #: Settings the product may give for one call, beside the input.
    call_config_keys = tuple(default_config)
    keeps = ("reviews", "ratings", "user_reviews", "flags", "verified_purchases")
    ACTIONS = ("submit_review", "get_rating", "get_reviews", "flag_review", "verify_purchase", "moderate",
               "update_review", "delete_review", "get_user_reviews", "get_pending_moderation")
    ADMIN_ACTIONS = ("moderate", "get_pending_moderation")
    #: Without these an action is done for nobody, or to nothing.
    NEEDS = {
        "get_rating": ("block_id",),
        "get_reviews": ("block_id",),
        "flag_review": ("review_id", "user_id"),
        "update_review": ("review_id", "user_id"),
        "delete_review": ("review_id",),
        "get_user_reviews": ("user_id",),
        "moderate": ("review_id",),
    }

    ui_schema = {
        'input': {'type': 'json', 'accept': None, 'placeholder': 'Review item id and metadata', 'multiline': True},
        'output': {'type': 'json', 'fields': [{'name': 'result', 'type': 'json', 'label': 'Result'}]},
        'params': [{'name': 'action', 'type': 'select', 'label': 'Action', 'options': list(ACTIONS)}],
        'quick_actions': [],
    }
    
    # Simple spam indicators (in production, use ML)
    SPAM_PATTERNS = [
        r"\b(buy now|click here|visit my|check out my)\b",
        r"\b(viagra|cialis|casino|lottery)\b",
        r"(.)\1{10,}",  # Repeated characters
        r"https?://\S{100,}",  # Very long URLs
    ]
    
    def __init__(self, hal_block=None, config: Dict = None):
        super().__init__(hal_block, config)
        self.reviews: Dict[str, List[Dict]] = {}  # block_id -> reviews
        self.ratings: Dict[str, Dict] = {}  # block_id -> aggregate stats
        self.user_reviews: Dict[str, List[str]] = {}  # user_id -> review_ids
        self.flags: Dict[str, List[Dict]] = {}  # review_id -> flags
        self.verified_purchases: set = set()  # (user_id, block_id) pairs
        
    async def _legacy_initialize(self) -> bool:
        """Initialize review system"""
        print("⭐ Review Block initializing...")
        print(f"   Min reviews for public: {self.config['min_reviews_for_public']}")
        print(f"   Auto-moderate: {self.config['auto_moderate']}")
        
        self.initialized = True
        return True
        
    @only_what_is_said(keep=("review_text",))  # an empty text takes the old one away
    async def process(self, input_data: Dict, params: Dict = None) -> Dict:
        """Execute review actions"""
        beside = params or {}
        data = one_call(input_data, beside)
        for name in ("is_admin", *self.call_config_keys):
            if name in data and beside.get(name) is None:
                return {"error": f"{name} is said only in the input; it is the product's to say, beside it"}
        action = data.get("action")
        
        actions = {
            "submit_review": self._submit_review,
            "get_rating": self._get_aggregate_rating,
            "get_reviews": self._get_reviews,
            "flag_review": self._flag_review,
            "verify_purchase": self._verify_purchase,
            "moderate": self._moderate_review,
            "update_review": self._update_review,
            "delete_review": self._delete_review,
            "get_user_reviews": self._get_user_reviews,
            "get_pending_moderation": self._get_pending_moderation
        }
        
        if action in self.ADMIN_ACTIONS and data.get("is_admin") is not True:
            return {"error": f"{action} is for an admin: the product says is_admin beside the input"}
        missing = [name for name in self.NEEDS.get(action, ()) if data.get(name) is None or not str(data[name]).strip()]
        if missing:
            return {"error": f"{' and '.join(missing)} required"}
        if action in actions:
            return await actions[action](data)
            
        return {"error": f"Unknown action: {action}", "available": list(actions.keys())}
        
    async def _submit_review(self, data: Dict) -> Dict:
        """Submit a new review"""
        block_id = data.get("block_id")
        user_id = data.get("user_id")
        rating = data.get("rating")  # 1-5
        review_text = data.get("review_text", "")
        
        # Validation
        if not block_id or not user_id or rating is None:
            return {"error": "block_id, user_id, and rating required"}
            
        wrong = self._unfit(rating, review_text)
        if wrong:
            return {"error": wrong}
            
        # Check for existing review
        existing = self._get_user_review_for_block(user_id, block_id)
        if existing:
            return {"error": "Already reviewed this block. Use update_review."}
            
        # Check verified purchase
        verified = (user_id, block_id) in self.verified_purchases
        if self.config["require_verified"] and not verified:
            return {"error": "Verified purchase required to review"}
            
        # Auto-moderation
        moderation_status = "approved"
        moderation_flags = []
        
        if self.config["auto_moderate"]:
            is_spam, spam_reasons = self._check_spam(review_text)
            if is_spam:
                moderation_status = "flagged"
                moderation_flags = spam_reasons
                
        # Create review
        review_id = f"rev_{hashlib.sha256(f'{user_id}:{block_id}:{datetime.utcnow()}'.encode()).hexdigest()[:16]}"
        
        review = {
            "id": review_id,
            "block_id": block_id,
            "user_id": user_id,
            "rating": rating,
            "review_text": review_text,
            "verified_purchase": verified,
            "created_at": datetime.utcnow().isoformat(),
            "updated_at": None,
            "status": moderation_status,
            "flags": moderation_flags,
            "helpful_count": 0,
            "not_helpful_count": 0
        }
        
        # Store
        if block_id not in self.reviews:
            self.reviews[block_id] = []
        self.reviews[block_id].append(review)
        
        if user_id not in self.user_reviews:
            self.user_reviews[user_id] = []
        self.user_reviews[user_id].append(review_id)
        
        # Update aggregate rating
        await self._update_aggregate_rating(block_id)
        
        return {
            "submitted": True,
            "review_id": review_id,
            "pending_moderation": moderation_status == "flagged",
            "verified": verified
        }
        
    async def _get_aggregate_rating(self, data: Dict) -> Dict:
        """Get aggregate rating for a block"""
        block_id = data.get("block_id")
        
        if block_id not in self.ratings:
            # Calculate on the fly
            await self._update_aggregate_rating(block_id)
            
        rating = self.ratings.get(block_id, {
            "average": 0.0,
            "total": 0,
            "distribution": {1: 0, 2: 0, 3: 0, 4: 0, 5: 0}
        })
        
        # Only show if enough reviews
        show_rating = rating.get("total", 0) >= self.config["min_reviews_for_public"]
        
        return {
            "block_id": block_id,
            "average_rating": round(rating.get("average", 0), 1) if show_rating else None,
            "total_reviews": rating.get("total", 0),
            "distribution": rating.get("distribution", {}) if show_rating else None,
            "show_rating": show_rating,
            "verified_reviews": rating.get("verified_count", 0)
        }
        
    async def _get_reviews(self, data: Dict) -> Dict:
        """Get reviews for a block"""
        block_id = data.get("block_id")
        filter_verified = data.get("verified_only", False)
        sort_by = data.get("sort", "newest")  # newest, highest, lowest, helpful
        limit = data.get("limit", 10)
        offset = data.get("offset", 0)
        
        reviews = self.reviews.get(block_id, [])
        
        # Filter
        if filter_verified:
            reviews = [r for r in reviews if r["verified_purchase"]]
            
        # Only show approved
        reviews = [r for r in reviews if r["status"] == "approved"]
        
        # Sort
        if sort_by == "newest":
            reviews.sort(key=lambda x: x["created_at"], reverse=True)
        elif sort_by == "highest":
            reviews.sort(key=lambda x: x["rating"], reverse=True)
        elif sort_by == "lowest":
            reviews.sort(key=lambda x: x["rating"])
        elif sort_by == "helpful":
            reviews.sort(
                key=lambda x: x["helpful_count"] - x["not_helpful_count"], 
                reverse=True
            )
            
        # A reader sees no user id, only a name made from it.
        paginated = [
            {**{k: v for k, v in r.items() if k != "user_id"}, "user_display": self._anonymize_user(r["user_id"])}
            for r in reviews[offset:offset + limit]
        ]
            
        return {
            "block_id": block_id,
            "reviews": paginated,
            "total": len(reviews),
            "limit": limit,
            "offset": offset
        }
        
    async def _flag_review(self, data: Dict) -> Dict:
        """Flag a review for moderation"""
        review_id = data.get("review_id")
        user_id = data.get("user_id")
        reason = data.get("reason", "inappropriate")
        
        # Find review
        review = self._find_review_by_id(review_id)
        if not review:
            return {"error": "Review not found"}
            
        # Can't flag own review
        if review["user_id"] == user_id:
            return {"error": "Cannot flag your own review"}
            
        # Check if already flagged by this user
        existing_flags = self.flags.get(review_id, [])
        if any(f["flagged_by"] == user_id for f in existing_flags):
            return {"error": "Already flagged this review"}
            
        # Add flag
        flag = {
            "review_id": review_id,
            "flagged_by": user_id,
            "reason": reason,
            "created_at": datetime.utcnow().isoformat()
        }
        
        if review_id not in self.flags:
            self.flags[review_id] = []
        self.flags[review_id].append(flag)
        
        # Auto-hide if threshold reached
        if len(self.flags[review_id]) >= self.config["flag_threshold"]:
            review["status"] = "under_review"
            await self._update_aggregate_rating(review["block_id"])
            
        return {
            "flagged": True,
            "review_id": review_id,
            "total_flags": len(self.flags[review_id])
        }
        
    async def _verify_purchase(self, data: Dict) -> Dict:
        """Verify a user-block purchase against the billing block's ledger.

        Fail-closed: no billing dependency wired, or no purchase record on
        the ledger, is a refusal — the pair is never minted verified out of
        thin air.
        """
        user_id = data.get("user_id")
        block_id = data.get("block_id")
        if not user_id or not block_id:
            return {"verified": False, "error": "user_id and block_id required"}

        billing = self.resolve_block("billing")
        if billing is None:
            return {
                "verified": False,
                "user_id": user_id,
                "block_id": block_id,
                "error": "billing block not wired — cannot verify purchase",
            }

        check = (await billing.execute(
            {"api_key": user_id, "block_id": block_id},
            {"action": "check_purchase"},
        )).get("result")
        if not isinstance(check, dict) or not check.get("purchased"):
            return {
                "verified": False,
                "user_id": user_id,
                "block_id": block_id,
                "error": "no purchase record for this block",
            }

        key = (user_id, block_id)
        self.verified_purchases.add(key)

        return {
            "verified": True,
            "user_id": user_id,
            "block_id": block_id
        }
        
    async def _moderate_review(self, data: Dict) -> Dict:
        """Admin action: moderate a review"""
        review_id = data.get("review_id")
        admin_id = data.get("admin_id")
        action = data.get("moderation_action")  # approve, reject, hide
        reason = data.get("reason", "")
        
        review = self._find_review_by_id(review_id)
        if not review:
            return {"error": "Review not found"}
            
        if action == "approve":
            review["status"] = "approved"
            review["moderation_note"] = reason
        elif action == "reject":
            review["status"] = "rejected"
            review["moderation_note"] = reason
        elif action == "hide":
            review["status"] = "hidden"
            review["moderation_note"] = reason
        else:
            return {"error": f"Unknown moderation action: {action}"}
            
        review["moderated_at"] = datetime.utcnow().isoformat()
        review["moderated_by"] = admin_id
        
        # Update aggregate if changed
        await self._update_aggregate_rating(review["block_id"])
        
        return {
            "moderated": True,
            "review_id": review_id,
            "new_status": review["status"]
        }
        
    async def _update_review(self, data: Dict) -> Dict:
        """Update an existing review"""
        review_id = data.get("review_id")
        user_id = data.get("user_id")
        rating = data.get("rating")
        review_text = data.get("review_text")
        
        review = self._find_review_by_id(review_id)
        if not review:
            return {"error": "Review not found"}
            
        if review["user_id"] != user_id:
            return {"error": "Can only update your own reviews"}

        if rating is None and review_text is None:
            return {"error": "Nothing to update: give a rating or a review_text"}

        wrong = self._unfit(rating, review_text)
        if wrong:
            return {"error": wrong}

        # Update fields
        if rating is not None:
            review["rating"] = rating
        if review_text is not None:
            review["review_text"] = review_text
            
        review["updated_at"] = datetime.utcnow().isoformat()
        
        # Re-moderate if text changed
        if review_text and self.config["auto_moderate"]:
            is_spam, spam_reasons = self._check_spam(review_text)
            if is_spam:
                review["status"] = "flagged"
                review["flags"] = spam_reasons
                
        # Update aggregate
        await self._update_aggregate_rating(review["block_id"])
        
        return {
            "updated": True,
            "review_id": review_id
        }
        
    async def _delete_review(self, data: Dict) -> Dict:
        """Delete a review"""
        review_id = data.get("review_id")
        user_id = data.get("user_id")
        is_admin = data.get("is_admin", False)
        
        review = self._find_review_by_id(review_id)
        if not review:
            return {"error": "Review not found"}
            
        if review["user_id"] != user_id and not is_admin:
            return {"error": "Permission denied"}
            
        # Remove from block reviews
        block_id = review["block_id"]
        self.reviews[block_id] = [
            r for r in self.reviews.get(block_id, []) 
            if r["id"] != review_id
        ]
        
        # Remove from user reviews
        owner = review["user_id"]  # an admin may be the one who deletes
        self.user_reviews[owner] = [
            rid for rid in self.user_reviews.get(owner, [])
            if rid != review_id
        ]
        
        # Update aggregate
        await self._update_aggregate_rating(block_id)
        
        return {
            "deleted": True,
            "review_id": review_id
        }
        
    async def _get_user_reviews(self, data: Dict) -> Dict:
        """Get all reviews by a user"""
        user_id = data.get("user_id")
        
        review_ids = self.user_reviews.get(user_id, [])
        reviews = []
        
        for rid in review_ids:
            review = self._find_review_by_id(rid)
            if review:
                reviews.append(review)
                
        return {
            "user_id": user_id,
            "reviews": reviews,
            "count": len(reviews),
            "trusted_status": len(reviews) >= self.config["trusted_reviewer_threshold"]
        }
        
    async def _get_pending_moderation(self, data: Dict) -> Dict:
        """Get reviews pending moderation (admin)"""
        pending = []
        
        for block_reviews in self.reviews.values():
            for review in block_reviews:
                if review["status"] in ["flagged", "under_review"]:
                    pending.append(review)
                    
        pending.sort(key=lambda x: x["created_at"])
        
        return {
            "pending": pending,
            "count": len(pending)
        }
        
    # Helper methods
    def _unfit(self, rating: Any, review_text: Any) -> Optional[str]:
        if rating is not None and (isinstance(rating, bool) or not isinstance(rating, (int, float)) or rating not in (1, 2, 3, 4, 5)):
            return "Rating must be 1-5"
        if review_text is not None and not isinstance(review_text, str):
            return "review_text must be text"
        if review_text and len(review_text) > self.config["max_review_length"]:
            return f"Review too long (max {self.config['max_review_length']} chars)"
        return None

    def _check_spam(self, text: str) -> tuple:
        """Check if review contains spam"""
        if not text:
            return False, []
            
        text_lower = text.lower()
        flags = []
        
        for pattern in self.SPAM_PATTERNS:
            if re.search(pattern, text_lower):
                flags.append(f"Matched pattern: {pattern[:30]}...")
                
        # Check for excessive caps
        caps_ratio = sum(1 for c in text if c.isupper()) / max(len(text), 1)
        if caps_ratio > 0.7 and len(text) > 20:
            flags.append("Excessive capitalization")
            
        # Check for repeated words
        words = text_lower.split()
        if len(words) > 10:
            word_counts = {}
            for word in words:
                word_counts[word] = word_counts.get(word, 0) + 1
            if any(count > len(words) * 0.3 for count in word_counts.values()):
                flags.append("Repeated words/spam pattern")
                
        return len(flags) > 0, flags
        
    def _find_review_by_id(self, review_id: str) -> Optional[Dict]:
        """Find review by ID across all blocks"""
        for block_reviews in self.reviews.values():
            for review in block_reviews:
                if review["id"] == review_id:
                    return review
        return None
        
    def _get_user_review_for_block(self, user_id: str, block_id: str) -> Optional[Dict]:
        """Check if user has reviewed block"""
        for review in self.reviews.get(block_id, []):
            if review["user_id"] == user_id:
                return review
        return None
        
    def _anonymize_user(self, user_id: str) -> str:
        """Create anonymous display name"""
        # Hash and take first 8 chars
        hashed = hashlib.sha256(user_id.encode()).hexdigest()[:8]
        return f"user_{hashed}"
        
    async def _update_aggregate_rating(self, block_id: str):
        """Update aggregate rating for a block"""
        reviews = self.reviews.get(block_id, [])
        approved = [r for r in reviews if r["status"] == "approved"]
        
        if not approved:
            self.ratings[block_id] = {
                "average": 0.0,
                "total": 0,
                "distribution": {1: 0, 2: 0, 3: 0, 4: 0, 5: 0},
                "verified_count": 0
            }
            return
            
        ratings = [r["rating"] for r in approved]
        distribution = {i: ratings.count(i) for i in range(1, 6)}
        verified_count = sum(1 for r in approved if r["verified_purchase"])
        
        self.ratings[block_id] = {
            "average": sum(ratings) / len(ratings),
            "total": len(approved),
            "distribution": distribution,
            "verified_count": verified_count
        }
        
    def health(self) -> Dict:
        h = {"name": self.name, "version": self.version}
        h["total_reviews"] = sum(len(r) for r in self.reviews.values())
        h["blocks_reviewed"] = len(self.reviews)
        persistent = place(self) is not None
        h["persistent"] = persistent
        h["storage"] = (
            "file" if persistent
            else "in-memory: reviews are lost on restart; set DATA_DIR"
        )
        h["verified_purchases"] = len(self.verified_purchases)
        h["pending_moderation"] = sum(
            1 for block_reviews in self.reviews.values()
            for r in block_reviews if r["status"] in ["flagged", "under_review"]
        )
        return h
