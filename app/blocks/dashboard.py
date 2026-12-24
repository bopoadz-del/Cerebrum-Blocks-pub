"""Dashboard Block - Real-time UI dashboard with widgets"""
from app.core.one_call import one_call
from app.core.universal_base import UniversalBlock
from typing import Dict, Any, List
import uuid
from datetime import datetime
from app.core.http_errors import error_kind


class DashboardBlock(UniversalBlock):
    """
    Dashboard Block - Aggregates data from all blocks for UI display
    
    Features:
    - Widget registry (charts, tables, metrics)
    - User-specific layouts
    - Data from the monitoring block; other sources say no_data
    """
    name = "dashboard"
    version = "1.0.0"
    requires = ["auth", "monitoring"]
    layer = 3  # Domain layer
    tags = ["ui", "platform", "dashboard", "domain"]
    description = (
        "Widgets and a layout for each user, kept in one file under DATA_DIR, and their data on demand. Data comes from the monitoring block; "
        "a widget with another source gets the answer no_data. There is no live stream: the page asks again. "
        "The user (user_id) said beside the input is the product's and a request cannot take another's place. "
        "Widgets added without a user are everybody's to see, and only a call without a user changes them."
    )
    keeps = ("widgets", "own_widgets", "layouts")
    default_config = {
        "default_layout": "grid",
        "refresh_interval": 30,  # seconds
        "max_widgets": 20,
        "theme": "light"
    }

    ui_schema = {
        'input': {'type': 'json', 'accept': None, 'placeholder': 'JSON payload for the selected action', 'multiline': True},
        'output': {'type': 'json', 'fields': [{'name': 'result', 'type': 'json', 'label': 'Result'}]},
        'params': [{'name': 'action', 'type': 'select', 'label': 'Action', 'options': ['render', 'add_widget', 'remove_widget', 'update_widget', 'get_metrics', 'list_widgets', 'save_layout', 'get_layout', 'subscribe_stream', 'get_snapshot'], 'default': 'render'}],
        'quick_actions': [],
    }
    
    def __init__(self, hal_block=None, config: Dict = None):
        super().__init__(hal_block, config)
        self.widgets: Dict[str, Dict] = {}  # widget_id -> widget_config, those of everybody
        self.own_widgets: Dict[str, Dict[str, Dict]] = {}  # user_id -> widget_id -> widget_config
        self.layouts: Dict[str, Dict] = {}  # user_id -> layout
        
    async def _legacy_initialize(self) -> bool:
        """Initialize dashboard with widget registry"""
        print("📊 Dashboard Block initialized")
        
        # Register default widgets
        self._register_default_widgets()
        
        # Load layouts from memory if available
        if hasattr(self, 'memory_block') and self.memory_block:
            layouts_data = await self.memory_block.execute({
                "action": "get", 
                "key": "dashboard:layouts"
            })
            if layouts_data.get("hit"):
                self.layouts = layouts_data.get("value", {})
                print(f"   Loaded {len(self.layouts)} user layouts")
        
        self.initialized = True
        return True
    
    def _register_default_widgets(self):
        """Register built-in dashboard widgets"""
        default_widgets = {
            "system_health": {
                "type": "status_grid",
                "title": "System Health",
                "data_source": "monitoring",
                "refresh": 10,
                "position": {"x": 0, "y": 0, "w": 2, "h": 1}
            },
            "provider_leaderboard": {
                "type": "chart",
                "chart_type": "bar",
                "title": "AI Provider Performance",
                "data_source": "monitoring",
                "refresh": 60,
                "position": {"x": 2, "y": 0, "w": 2, "h": 2}
            },
            "api_usage": {
                "type": "metric_cards",
                "title": "API Usage Today",
                "data_source": "auth",
                "metrics": ["requests", "errors", "latency"],
                "refresh": 30,
                "position": {"x": 0, "y": 1, "w": 2, "h": 1}
            },
            "recent_activity": {
                "type": "table",
                "title": "Recent API Calls",
                "data_source": "memory",
                "columns": ["time", "user", "block", "status"],
                "limit": 10,
                "refresh": 15,
                "position": {"x": 0, "y": 2, "w": 4, "h": 2}
            },
            "cost_overview": {
                "type": "chart",
                "chart_type": "line",
                "title": "Cost Trends",
                "data_source": "billing",
                "refresh": 300,
                "position": {"x": 0, "y": 4, "w": 2, "h": 2}
            }
        }
        
        for widget_id, config in default_widgets.items():
            self.widgets[widget_id] = {
                **config,
                "id": widget_id,
                "enabled": True,
                "created_at": datetime.utcnow().isoformat()
            }
        
        print(f"   Registered {len(self.widgets)} default widgets")
    
    async def process(self, input_data: Dict, params: Dict = None) -> Dict:
        """Handle dashboard actions"""
        input_data = one_call(input_data, params)
        action = input_data.get("action")
        
        if action == "render":
            return await self._render_dashboard(input_data)
        elif action == "add_widget":
            return await self._add_widget(input_data)
        elif action == "remove_widget":
            return await self._remove_widget(input_data)
        elif action == "update_widget":
            return await self._update_widget(input_data)
        elif action == "get_metrics":
            return await self._get_metrics(input_data)
        elif action == "list_widgets":
            seen = self._seen_by(input_data)
            return {"widgets": list(seen.values()), "count": len(seen)}
        elif action == "save_layout":
            return await self._save_layout(input_data)
        elif action == "get_layout":
            return await self._get_layout(input_data)
        elif action == "subscribe_stream":
            return await self._subscribe_stream(input_data)
        elif action == "get_snapshot":
            return await self._get_snapshot(input_data)
            
        return {"error": f"Unknown action: {action}"}
    
    def _seen_by(self, data: Dict) -> Dict[str, Dict]:
        """Everybody's widgets and this user's own."""
        user_id = data.get("user_id")
        return {**self.widgets, **(self.own_widgets.get(str(user_id), {}) if user_id is not None else {})}

    def _changed_by(self, data: Dict) -> Dict[str, Dict]:
        """The widgets this call may change: the user's own, or everybody's where no user is said."""
        user_id = data.get("user_id")
        return self.widgets if user_id is None else self.own_widgets.setdefault(str(user_id), {})

    async def _render_dashboard(self, data: Dict) -> Dict:
        """Render dashboard for user with live data"""
        user_id = data.get("user_id", "default")
        seen = self._seen_by(data)
        layout = self.layouts.get(user_id, self._get_default_layout(seen))
        
        # Fetch live data for each widget
        widgets_with_data = []
        absent = []
        for widget_id in layout.get("widgets", list(seen)):
            if widget_id not in seen:
                absent.append(widget_id)
            else:
                widget = seen[widget_id].copy()
                widget["data"] = await self._fetch_widget_data(widget)
                widgets_with_data.append(widget)
        
        return {
            "layout": layout,
            "widgets": widgets_with_data,
            "widgets_not_there": absent,
            "theme": self.config.get("theme", "light"),
            "refresh_interval": self.config.get("refresh_interval", 30),
            "generated_at": datetime.utcnow().isoformat()
        }
    
    async def _fetch_widget_data(self, widget: Dict) -> Dict:
        """Fetch live data for a widget from its source"""
        source = widget.get("data_source")
        
        try:
            monitoring = self._monitoring() if source == "monitoring" else None
            if monitoring is not None:
                report = "leaderboard" if widget["type"] == "chart" else "health_report"
                return await monitoring.execute({"action": report})

            elif source == "auth" and hasattr(self, 'auth_block'):
                return await self.auth_block.execute({
                    "action": "get_usage",
                    "key": "*",
                    "window": "24h"
                })
                
            elif source == "memory" and hasattr(self, 'memory_block'):
                return await self.memory_block.execute({"action": "stats"})
                
        except Exception as e:
            return {"error": str(e), "error_kind": error_kind(e), "source": source}
        
        return {"status": "no_data", "source": source}
    
    def _monitoring(self):
        return getattr(self, "monitoring_block", None) or self.resolve_block("monitoring")

    async def _add_widget(self, data: Dict) -> Dict:
        """Add custom widget to dashboard"""
        if not any(str(data.get(name) or "").strip() for name in ("title", "data_source")):
            return {"error": "a widget needs a title or a data_source; nothing was added"}
        widget_id = data.get("widget_id") or f"custom_{uuid.uuid4().hex[:8]}"
        seen = self._seen_by(data)
        if widget_id in seen:
            return {"error": f"widget {widget_id} is there already; use update_widget"}

        if len(seen) >= self.config.get("max_widgets", 20):
            return {"error": "Maximum widgets reached"}
        
        self._changed_by(data)[widget_id] = {
            "id": widget_id,
            "type": data.get("type", "metric"),
            "title": data.get("title", "New Widget"),
            "data_source": data.get("data_source"),
            "config": data.get("config", {}),
            "position": data.get("position", {"x": 0, "y": 0, "w": 1, "h": 1}),
            "enabled": True,
            "created_at": datetime.utcnow().isoformat()
        }
        
        return {"added": True, "widget_id": widget_id, "total": len(seen) + 1}
    
    async def _remove_widget(self, data: Dict) -> Dict:
        """Remove widget from dashboard"""
        widget_id = data.get("widget_id")
        if self._changed_by(data).pop(widget_id, None) is not None:
            return {"removed": True, "widget_id": widget_id}
        return self._not_there(widget_id)

    def _not_there(self, widget_id: Any) -> Dict:
        return {"error": "This widget is everybody's; one user does not change it" if widget_id in self.widgets else "Widget not found"}
    
    async def _update_widget(self, data: Dict) -> Dict:
        """Update widget configuration"""
        widget_id = data.get("widget_id")
        widgets = self._changed_by(data)
        if widget_id not in widgets:
            return self._not_there(widget_id)
        
        updates = data.get("updates")
        if not isinstance(updates, dict) or not updates or updates.get("id", widget_id) != widget_id:
            return {"error": "updates must be an object with what changes; the id does not"}
        widgets[widget_id].update(updates)
        
        return {"updated": True, "widget_id": widget_id}
    
    async def _get_metrics(self, data: Dict) -> Dict:
        """Get aggregated metrics from monitoring"""
        metrics = {}
        
        monitoring = self._monitoring()
        if monitoring is not None:
            metrics["providers"] = await monitoring.execute({
                "action": "leaderboard"
            })
            metrics["health"] = await monitoring.execute({
                "action": "health_report"
            })
        
        if hasattr(self, 'auth_block'):
            metrics["usage"] = await self.auth_block.execute({
                "action": "get_usage",
                "key": "*"
            })
        
        return {
            "metrics": metrics,
            "timestamp": datetime.utcnow().isoformat()
        }
    
    async def _save_layout(self, data: Dict) -> Dict:
        """Save user-specific layout"""
        user_id = data.get("user_id", "default")
        layout = data.get("layout")
        if not isinstance(layout, dict) or not layout:
            return {"error": "layout must be an object; nothing was saved"}

        self.layouts[user_id] = {
            **layout,
            "saved_at": datetime.utcnow().isoformat()
        }
        
        # Persist to memory if available
        if hasattr(self, 'memory_block') and self.memory_block:
            await self.memory_block.execute({
                "action": "set",
                "key": "dashboard:layouts",
                "value": self.layouts,
                "ttl": 86400 * 7  # 7 days
            })
        
        return {"saved": True, "user_id": user_id}
    
    async def _get_layout(self, data: Dict) -> Dict:
        """Get user layout"""
        user_id = data.get("user_id", "default")
        return {
            "layout": self.layouts.get(user_id, self._get_default_layout(self._seen_by(data))),
            "user_id": user_id
        }
    
    def _get_default_layout(self, seen: Dict[str, Dict]) -> Dict:
        """Get default layout configuration"""
        return {
            "name": "default",
            "type": self.config.get("default_layout", "grid"),
            "widgets": list(seen),
            "columns": 4,
            "row_height": 100
        }
    
    async def _subscribe_stream(self, data: Dict) -> Dict:
        """There is no stream, and the answer says so."""
        return {"error": f"there is no live stream; ask render again, every {self.config.get('refresh_interval', 30)} seconds for example"}

    async def _get_snapshot(self, data: Dict) -> Dict:
        """Get full dashboard snapshot for export"""
        user_id = data.get("user_id")
        return {
            "widgets": self._seen_by(data),
            **({"widgets_by_user": self.own_widgets} if user_id is None else {}),
            "layouts": self.layouts if user_id is None else {k: v for k, v in self.layouts.items() if k == user_id},
            "config": {name: self.config.get(name) for name in self.default_config},
            "generated_at": datetime.utcnow().isoformat()
        }
    
    def health(self) -> Dict:
        """Dashboard health status"""
        h = {"name": self.name, "version": self.version}
        h["widgets"] = len(self.widgets) + sum(len(own) for own in self.own_widgets.values())
        h["layouts"] = len(self.layouts)
        h["theme"] = self.config.get("theme", "light")
        return h
