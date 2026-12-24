"""Orchestrator Block - The Chain Master with Type Validation"""

import logging
from typing import Any, Dict, List, Optional, Callable
from dataclasses import dataclass
from app.core.universal_base import UniversalBlock
from app.core.data_transformer import DataTransformer, transform as _transform_data
from app.core.input_adapter import adapt_input

logger = logging.getLogger(__name__)


@dataclass
class ChainStep:
    """Validated chain step with type information"""
    index: int
    block_name: str
    block: Any
    input_type: str
    output_type: str
    params: Dict
    input_mapping: Optional[Dict[str, str]] = None
    #: False when the step does not take the previous step's output as its
    #: input (it names its own input, or its params fully set its work).
    consumes_previous: bool = True

    def to_dict(self) -> Dict:
        return {
            "index": self.index,
            "block": self.block_name,
            "input_type": self.input_type,
            "output_type": self.output_type,
            "params": self.params,
            "input_mapping": self.input_mapping,
            "consumes_previous": self.consumes_previous,
        }


@dataclass
class TypeValidationError:
    """Type mismatch between steps"""
    step_index: int
    from_block: str
    to_block: str
    expected_type: str
    actual_type: str
    message: str
    
    def to_dict(self) -> Dict:
        return {
            "step": self.step_index,
            "from": self.from_block,
            "to": self.to_block,
            "expected": self.expected_type,
            "actual": self.actual_type,
            "message": self.message
        }


class OrchestratorBlock(UniversalBlock):
    """Execute chains of blocks with automatic type validation and conversion.
    
    Key features:
    1. Type validation between steps - checks if step N-1 output matches step N input
    2. DataTransformer converts compatible but different formats automatically
    3. Fail-fast with clear error messages showing exactly what's wrong
    4. Execution graph built upfront - validates entire chain before any execution
    5. Standardized context passing with input_mapping support
    """

    name = "orchestrator"
    version = "2.0.0"
    description = "Chain execution engine with type validation"
    layer = 2
    tags = ["ai", "core", "orchestrator", "chain", "typed"]
    requires = ["memory", "traffic_manager"]

    default_config = {
        "max_steps": 50,
        "persist_steps": True,
        "fail_fast": True,
    }
    #: max_steps is a resource guard: a caller may lower it per call
    #: (params.max_steps), never raise it.
    call_config_keys = ("fail_fast", "persist_steps")

    ui_schema = {
        "input": {
            "type": "json",
            "accept": None,
            "placeholder": '{"steps": [{"block": "chat", "params": {}}]}',
            "multiline": True
        },
        "input_fields": [
            {"name": "steps", "type": "array", "required": True,
             "label": 'The chain: a list of steps {"block": name, "params": {...}, '
                      '"input": ...?, "input_mapping": {...}?}. A step consumes the previous step\'s '
                      'output unless it names its own "input" (null = none) or its params fully '
                      "set its work: an action the block declares input-free (input_free), or "
                      "every input field the block requires for that action. Types are checked "
                      "only where output flows into a step. A step's params are its call params "
                      "and fields of an object input"},
            {"name": "initial_input", "type": "json",
             "label": "Input of the first step (unless that step names its own)"},
        ],
        "output": {
            "type": "json",
            "fields": [
                {"name": "steps_executed", "type": "number", "label": "Steps"},
                {"name": "final_output", "type": "json", "label": "Output"},
                {"name": "type_conversions", "type": "json", "label": "Conversions"}
            ]
        },
        "quick_actions": [
            {"icon": "⛓️", "label": "Run Chain", "prompt": '{"steps":[{"block":"chat","params":{}}],"initial_input":"Hello"}'},
            {"icon": "📊", "label": "Chain Status", "prompt": "Get status of current chain execution"}
        ]
    }

    def __init__(self, hal_block=None, config=None):
        super().__init__(hal_block, config)
        self._registry = {}
        self._instance_cache = {}
        self._create_block_fn = None
        self._memory_fn = None
        self._progress_callback: Optional[Callable] = None

    def set_platform(self, registry, instance_cache, create_block_fn, memory_fn=None):
        """Wire platform services from main.py"""
        self._registry = registry
        self._instance_cache = instance_cache
        self._create_block_fn = create_block_fn
        self._memory_fn = memory_fn

    def set_progress_callback(self, callback: Callable):
        """Set callback for progress updates"""
        self._progress_callback = callback

    def _report_progress(self, step_index: int, step_label: str, status: str,
                         details: Dict = None):
        """Report step progress"""
        if self._progress_callback:
            self._progress_callback({
                "step": step_index,
                "label": step_label,
                "status": status,
                "details": details or {}
            })

    # ── MCP Contract Discovery ─────────────────────────────────────────────────

    def _discover_block_capabilities(self, block_name: str) -> Dict:
        """
        Discover block capabilities via MCP schema.

        This is the CONTRACT layer - tells us what the block can do.
        After discovery, we call .execute() directly (PERFORMANCE layer).
        """
        from app.core.mcp_registry import mcp_registry

        try:
            return mcp_registry.get_block_schema(block_name)
        except Exception:
            # Fallback to direct inspection
            if block_name in self._registry:
                block = self._registry[block_name]()
                return block.get_mcp_schema()
            raise ValueError(f"Block '{block_name}' not found")

    async def _execute_via_mcp_contract(
        self,
        block_name: str,
        input_data: Any,
        params: Dict
    ) -> Dict:
        """
        Execute using MCP contract but with direct call.

        Flow:
        1. Check MCP schema to validate capability exists
        2. Call .execute() directly (no HTTP overhead)
        3. Return result

        This gives us MCP standards without performance penalty.
        """
        # Discover capabilities (MCP contract)
        schema = self._discover_block_capabilities(block_name)

        # Validate action exists in schema
        action = params.get('action')
        if action:
            # Could validate against schema here
            pass

        # Direct execution (performance optimization)
        block = await self._resolve_block(block_name)
        if not block:
            if block_name not in self._registry:
                raise ValueError(f"Block '{block_name}' not found")
            block = self._create_block_fn(self._registry[block_name])
            self._instance_cache[block_name] = block

        # Direct .execute() call - FAST (no HTTP)
        result = await block.execute(input_data, params)

        # Mark execution path for debugging
        if isinstance(result, dict):
            result.setdefault('_execution', {})
            result['_execution'] = {
                'path': 'direct',
                'contract': 'mcp',
                'block': block_name
            }

        return result

    def _get_block_type_info(self, block: Any) -> tuple[str, str]:
        """Get input and output types from a block"""
        # Prefer explicit type declarations from TypedBlock
        if hasattr(block, 'accepted_input_types') and block.accepted_input_types:
            input_type = block.accepted_input_types[0]
        elif hasattr(block, 'input_schema') and block.input_schema and hasattr(block.input_schema, 'content_type'):
            input_type = block.input_schema.content_type.value
        elif hasattr(block, 'get_input_type'):
            input_type = block.get_input_type()
        else:
            # Infer from ui_schema or default
            input_type = self._infer_input_type(block)
        
        if hasattr(block, 'produced_output_types') and block.produced_output_types:
            output_type = block.produced_output_types[0]
        elif hasattr(block, 'output_schema') and block.output_schema and hasattr(block.output_schema, 'content_type'):
            output_type = block.output_schema.content_type.value
        elif hasattr(block, 'get_output_type'):
            output_type = block.get_output_type()
        else:
            output_type = self._infer_output_type(block)
        
        return input_type, output_type
    
    def _infer_input_type(self, block: Any) -> str:
        """Infer input type from block ui_schema"""
        ui = getattr(block, 'ui_schema', {})
        input_spec = ui.get('input', {})
        input_type = input_spec.get('type', 'text')
        
        type_mapping = {
            'file': DataTransformer.FILE,
            'text': DataTransformer.TEXT,
            'json': DataTransformer.JSON,
            'image': DataTransformer.IMAGE,
            'pdf': DataTransformer.PDF,
        }
        return type_mapping.get(input_type, DataTransformer.UNKNOWN)
    
    def _infer_output_type(self, block: Any) -> str:
        """Infer output type from block ui_schema"""
        ui = getattr(block, 'ui_schema', {})
        output_spec = ui.get('output', {})
        output_type = output_spec.get('type', 'json')
        
        type_mapping = {
            'text': DataTransformer.TEXT,
            'json': DataTransformer.JSON,
            'table': DataTransformer.TABLE,
            'image': DataTransformer.IMAGE,
        }
        return type_mapping.get(output_type, DataTransformer.UNKNOWN)

    async def _resolve_block(self, block_name: str):
        """Get or create block instance (platform when injected, else the
        server's admitted registry, else the Store registry standalone)."""
        if block_name == self.name:
            return None  # a chain cannot recurse into the orchestrator
        return self.resolve_block(block_name)

    async def build_execution_graph(self, steps: List[Dict], initial_input: Any = None) -> tuple[List[ChainStep], List[TypeValidationError]]:
        """Build execution plan and validate entire chain upfront.
        
        Returns:
            (validated_steps, validation_errors)
            If errors exist, chain should not be executed.
        """
        validated_steps = []
        validation_errors = []
        prev_output_type = DataTransformer.detect_type(initial_input) if initial_input else DataTransformer.UNKNOWN
        
        for i, step_config in enumerate(steps):
            block_name = step_config.get("block")
            step_params = step_config.get("params", {})
            input_mapping = step_config.get("input_mapping")
            
            if not block_name:
                validation_errors.append(TypeValidationError(
                    step_index=i,
                    from_block=steps[i-1].get("block", "initial") if i > 0 else "initial",
                    to_block="unknown",
                    expected_type="any",
                    actual_type="none",
                    message=f"Step {i}: Missing block name"
                ))
                continue
            
            # Resolve block
            block = await self._resolve_block(block_name)
            if not block:
                validation_errors.append(TypeValidationError(
                    step_index=i,
                    from_block=steps[i-1].get("block", "initial") if i > 0 else "initial",
                    to_block=block_name,
                    expected_type="any",
                    actual_type="none",
                    message=f"Step {i}: Block '{block_name}' not found"
                ))
                continue
            
            # Skip containers
            if block_name.startswith("container_"):
                validation_errors.append(TypeValidationError(
                    step_index=i,
                    from_block=steps[i-1].get("block", "initial") if i > 0 else "initial",
                    to_block=block_name,
                    expected_type="any",
                    actual_type="container",
                    message=f"Step {i}: Container '{block_name}' cannot be executed in a chain"
                ))
                continue
            
            # Get type info
            input_type, output_type = self._get_block_type_info(block)

            # Type compatibility is demanded only where data flows: a step
            # that names its own "input" (null = it takes none), or whose
            # params fully set its work, does not consume the previous
            # step's output.
            consumes_previous = self._consumes_previous(step_config, block)

            # Validate type compatibility with previous step
            if consumes_previous and i > 0 and prev_output_type != DataTransformer.UNKNOWN:
                compatible = DataTransformer.are_compatible(prev_output_type, input_type)
                # Fallback: case-insensitive + known cross-type compatibilities
                if not compatible:
                    s = (prev_output_type or "").lower()
                    t = (input_type or "").lower()
                    if s == t:
                        compatible = True
                    elif s == "pdf" and t == "image":
                        compatible = True
                    elif s == "file" and t in ["pdf", "image", "pdfcontent", "imagecontent", "filecontent"]:
                        compatible = True
                if not compatible:
                    prev_block = steps[i-1].get("block", "initial")
                    validation_errors.append(TypeValidationError(
                        step_index=i,
                        from_block=prev_block,
                        to_block=block_name,
                        expected_type=input_type,
                        actual_type=prev_output_type,
                        message=f"Step {i} ({block_name}) expects {input_type} but step {i-1} ({prev_block}) produces {prev_output_type}"
                    ))
            
            # Create validated step
            chain_step = ChainStep(
                index=i,
                block_name=block_name,
                block=block,
                input_type=input_type,
                output_type=output_type,
                params=step_params,
                input_mapping=input_mapping,
                consumes_previous=consumes_previous,
            )
            validated_steps.append(chain_step)
            
            # Update for next iteration
            prev_output_type = output_type
        
        return validated_steps, validation_errors

    @staticmethod
    def _refuse(message: str, **extra) -> Dict[str, Any]:
        return {"status": "error", "error": message, **extra}

    @staticmethod
    def _has_own_input(step_config: Any) -> bool:
        """A step that names its own ``input`` (``null`` meaning it takes
        none) does not consume the previous step's output."""
        return isinstance(step_config, dict) and "input" in step_config

    @staticmethod
    def _dispatch_key(block: Any) -> Optional[str]:
        """The key a caller uses to pick what ``block`` does, if any."""
        for attr, key in (("ACTIONS", "action"), ("OPERATIONS", "operation")):
            if getattr(block, attr, None):
                return key
        return None

    @staticmethod
    def _required_inputs(block: Any, action: Optional[str]) -> List[tuple]:
        """``(field, alternatives)`` for every input field ``block`` declares
        required for ``action``: its input schema's required fields, and its
        documented input fields that are required (for every action, or for
        this one through ``required_for``)."""
        out: List[tuple] = []
        schema = getattr(block, "input_schema", None)
        required = getattr(schema, "required_fields", None)
        if required is None and isinstance(schema, dict):
            required = schema.get("required")
        for name in required or ():
            if isinstance(name, str):
                out.append((name, ()))
        ui = getattr(block, "ui_schema", None)
        for entry in (ui.get("input_fields") if isinstance(ui, dict) else None) or []:
            if not isinstance(entry, dict) or not isinstance(entry.get("name"), str):
                continue
            applies = entry.get("actions")
            if applies and action not in applies:
                continue
            if entry.get("required") or (action and action in (entry.get("required_for") or ())):
                out.append((entry["name"], tuple(entry.get("required_unless") or ())))
        return out

    def _consumes_previous(self, step_config: Any, block: Any) -> bool:
        """Does this step take the previous step's output as its input?

        Not when it names its own ``input``, nor when its params fully set
        its work: the action it selects is one the block declares
        input-free (``INPUT_FREE_ACTIONS``: a list, a catalogue, a count, a
        health check), or its params give every input field the block
        requires for that action.
        """
        if self._has_own_input(step_config):
            return False
        params = step_config.get("params") if isinstance(step_config, dict) else None
        params = params if isinstance(params, dict) else {}
        key = self._dispatch_key(block)
        action = params.get(key) if key else None
        action = action if isinstance(action, str) else None
        if action and action in (getattr(block, "INPUT_FREE_ACTIONS", ()) or ()):
            return False
        required = self._required_inputs(block, action)
        if required and all(name in params or any(alt in params for alt in alts)
                            for name, alts in required):
            return False
        return True

    @staticmethod
    def _step_call(data: Any, step_params: Dict) -> tuple:
        """The (input, params) a step block is called with.

        The step's declared ``params`` are its call params and win over any
        same-named key of the data it receives (a value that flowed from the
        previous step never shadows what the chain declared for this step).
        When the step's input is an object -- or there is none -- the params
        are also fields of it, as when a Store caller passes a block's fields
        individually, so a block that reads a field from its input object
        honours a param given for it. The data's keys stay in the params for
        blocks that read only params.
        """
        step_params = dict(step_params or {})
        if isinstance(data, dict):
            data = {**data, **step_params}
            params = {**data}
        elif data is None and step_params:
            data = dict(step_params)
            params = dict(step_params)
        else:
            params = step_params
        return data, params

    @staticmethod
    def _check_steps(steps: Any) -> Optional[str]:
        if not isinstance(steps, list):
            return f"steps must be a list of step objects (got {type(steps).__name__})"
        if not steps:
            return "steps must contain at least one step"
        for i, step in enumerate(steps):
            if not isinstance(step, dict):
                return f"step {i} must be an object with a 'block' (got {type(step).__name__})"
            block = step.get("block")
            if not isinstance(block, str) or not block.strip():
                return f"step {i} has no block: each step needs 'block' (a block name)"
            if "params" in step and step["params"] is not None and not isinstance(step["params"], dict):
                return f"step {i}: params must be an object"
            mapping = step.get("input_mapping")
            if mapping is not None and not isinstance(mapping, dict):
                return f"step {i}: input_mapping must be an object"
        return None

    async def process(self, input_data: Any, params: Dict = None) -> Dict:
        """Execute chain with type validation and conversion."""
        params = params if isinstance(params, dict) else {}
        steps = params.get("steps")
        if steps is None:
            if isinstance(input_data, dict):
                steps = input_data.get("steps")
                input_data = input_data.get("initial_input")
            elif input_data is not None and not isinstance(input_data, str):
                return self._refuse(
                    "input must be an object with 'steps' (and optionally "
                    f"'initial_input'), got {type(input_data).__name__}"
                )
        elif params.get("initial_input") is not None:
            input_data = params["initial_input"]
        elif isinstance(input_data, dict) and ("initial_input" in input_data or "steps" in input_data):
            # The input is the call itself, and names what the first step gets.
            of_the_chain = {"steps", "max_steps", "continue_on_error", *self.call_config_keys}
            input_data = input_data["initial_input"] if "initial_input" in input_data else {k: v for k, v in input_data.items() if k not in of_the_chain} or None
        if steps is None:
            return self._refuse("orchestrator requires 'steps': a list of {block, params}")
        problem = self._check_steps(steps)
        if problem:
            return self._refuse(problem)

        max_steps = int(self.config.get("max_steps") or 50)
        requested = params.get("max_steps")
        if isinstance(requested, int) and not isinstance(requested, bool) and requested > 0:
            max_steps = min(max_steps, requested)
        if len(steps) > max_steps:
            return self._refuse(f"Chain exceeds max_steps ({max_steps})")
        fail_fast = bool(self.config.get("fail_fast", True))

        # Build execution graph and validate upfront
        self._report_progress(-1, "validation", "running", {"message": "Validating chain types..."})
        validated_steps, validation_errors = await self.build_execution_graph(steps, input_data)
        
        if validation_errors and fail_fast:
            return self._refuse(
                "Chain validation failed",
                validation_errors=[e.to_dict() for e in validation_errors],
                details="Fix the problems above before executing the chain",
            )

        self._report_progress(-1, "validation", "done", {"steps_validated": len(validated_steps)})

        # Execute chain
        context = input_data
        results = []
        type_conversions = []
        # Steps that could not be planned at all (fail_fast off) are failures;
        # a tolerated type warning on a step that still runs is not.
        planned = {v.index for v in validated_steps}
        failed_steps = sorted({e.step_index for e in validation_errors if e.step_index not in planned})
        stopped_early = False

        for step in validated_steps:
            self._report_progress(step.index, step.block_name, "running")
            own_input = not step.consumes_previous
            if own_input:
                # Nothing flows into this step: its own input (none when it
                # names none; its params then are the fields of its input).
                context = steps[step.index].get("input")

            # Transform input if needed (type conversion + field mapping)
            current_type = DataTransformer.detect_type(context)

            # A typed block takes its input in its schema's shape; an untyped
            # block takes exactly what a direct caller would give it (its
            # declared input), so its input is not re-wrapped here.
            if getattr(step.block, "input_schema", None) is not None:
                context = adapt_input(context, step.block)

            # Skip runtime type check for step 0 (initial input is caller-provided)
            if step.index > 0 and not own_input and current_type != step.input_type \
                    and current_type != DataTransformer.UNKNOWN:
                compatible = DataTransformer.are_compatible(current_type, step.input_type)
                # Fallback: case-insensitive + known cross-type compatibilities
                if not compatible:
                    s = (current_type or "").lower()
                    t = (step.input_type or "").lower()
                    if s == t:
                        compatible = True
                    elif s == "pdf" and t == "image":
                        compatible = True
                    elif s == "file" and t in ["pdf", "image", "pdfcontent", "imagecontent", "filecontent"]:
                        compatible = True
                    elif s == "json" and t in ["file", "pdf", "image"]:
                        # URL/file_path/path dicts are file inputs, not generic JSON
                        if isinstance(context, dict) and any(k in context for k in ("url", "file_path", "path")):
                            compatible = True
                # Special case: file path dicts are valid input for PDF/image/file blocks
                if not compatible and current_type == DataTransformer.FILE:
                    if step.input_type in ["PDFContent", "ImageContent", "FileContent"]:
                        compatible = True
                if compatible:
                    context, conversion_op = _transform_data(
                        context, 
                        step.input_type,
                        field_mapping=step.input_mapping
                    )
                    if conversion_op != "no_change":
                        type_conversions.append({
                            "step": step.index,
                            "block": step.block_name,
                            "from": current_type,
                            "to": step.input_type,
                            "operation": conversion_op
                        })
                elif fail_fast:
                    return self._refuse(
                        f"Type mismatch: {step.block_name} expects {step.input_type} "
                        f"but received {current_type}",
                        step=step.index, block=step.block_name, partial_results=results,
                    )
            
            # Apply field mapping if no type conversion happened
            if step.input_mapping and isinstance(context, dict):
                context = DataTransformer._apply_field_mapping(context, step.input_mapping)

            # A block's answer holds more than the next one takes. What flowed
            # here and the block has no field for stays behind; what the chain
            # itself says for this step is handed on whole.
            takes = getattr(step.block, "takes", None)
            if takes and step.index > 0 and not own_input and isinstance(context, dict):
                context = {k: v for k, v in context.items() if k in takes}

            # The step's declared params reach the block as params and, for an
            # object input, as fields of it; they win over flowed data.
            context, merged_params = self._step_call(context, step.params)

            # Through the traffic manager when one is wired (it executes the
            # step), else directly -- never both.
            traffic = self.get_dep("traffic_manager")
            if traffic is not None:
                routed = await traffic.execute(
                    {"source": self.name, "target": step.block_name,
                     "payload": context, "params": merged_params},
                    {"operation": "route"},
                )
                route_result = routed.get("result") if isinstance(routed, dict) else None
                if isinstance(route_result, dict) and route_result.get("status") == "queued":
                    return {
                        "status": "queued",
                        "step": step.index,
                        "block": step.block_name,
                        "job_id": route_result.get("job_id"),
                        "partial_results": results
                    }
                if routed.get("status") == "error":
                    inner = (route_result or {}).get("target_result")
                    result = {"status": "error",
                              "result": inner if inner is not None else route_result}
                else:
                    result = {"status": "success", "result": route_result.get("result")}
            else:
                result = await step.block.execute(context, merged_params)

            ok = isinstance(result, dict) and result.get("status") != "error"
            results.append({
                "step": step.index,
                "block": step.block_name,
                "success": ok,
                "result": result
            })

            # Extract typed output for next step
            context = self._extract_output(step.block, result)
            
            self._report_progress(step.index, step.block_name, "done", {"success": ok})

            # Persist to memory
            if self.config.get("persist_steps", True):
                await self._persist_step(step.index, step.block_name, context)

            if not ok:
                failed_steps.append(step.index)
                # Stop on error unless continue_on_error is set
                if not params.get("continue_on_error"):
                    stopped_early = step.index < len(steps) - 1
                    break

        summary = {
            "steps_executed": len(results),
            "steps_total": len(steps),
            "final_output": context,
            "results": results,
            "type_conversions": type_conversions,
            "validation_passed": len(validation_errors) == 0,
            "validation_errors": [e.to_dict() for e in validation_errors],
            "failed_steps": sorted(failed_steps),
        }
        if not failed_steps:
            return {"status": "success", **summary}
        succeeded = [r for r in results if r["success"]]
        if params.get("continue_on_error") and succeeded and not stopped_early:
            # The caller asked to keep going: a partial chain is its answer.
            return {"status": "partial", **summary}
        return {
            "status": "error",
            "error": f"chain failed at step {min(failed_steps)}",
            **summary,
        }

    def _extract_output(self, block: Any, result: Dict) -> Any:
        """Extract typed output from execution result."""
        # If block has extract_output method (TypedBlock)
        if hasattr(block, 'extract_output'):
            return block.extract_output(result)
        
        # Otherwise use smart extraction
        if not isinstance(result, dict):
            return result
        
        # Get inner result
        inner = result.get("result", result)
        
        # Remove metadata keys
        if isinstance(inner, dict):
            metadata_keys = {'block', 'request_id', 'status', 'confidence', 
                           'source_id', 'metadata', 'processing_time_ms'}
            cleaned = {k: v for k, v in inner.items() if k not in metadata_keys}
            return cleaned if cleaned else inner
        
        return inner

    async def _persist_step(self, step_index: int, block_name: str, context: Any):
        """Persist chain step to memory."""
        memory = self.get_dep("memory") or (None if self._memory_fn else self.resolve_block("memory"))
        if memory:
            try:
                await memory.execute({
                    "action": "set",
                    "key": f"chain:{step_index}:{block_name}",
                    "value": context,
                    "ttl": 3600
                })
            except Exception:
                logger.exception("orchestrator: memory persist failed (step=%d block=%s)", step_index, block_name)
        elif self._memory_fn:
            try:
                mem = self._memory_fn()
                await mem.execute({
                    "action": "set",
                    "key": f"chain:{step_index}:{block_name}",
                    "value": context,
                    "ttl": 3600
                })
            except Exception:
                logger.exception("orchestrator: memory_fn persist failed (step=%d block=%s)", step_index, block_name)
