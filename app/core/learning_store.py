"""The stores a learning engine is handed. The code is the block's own, in block_registry/learning_engine/learning_core."""

from block_registry.learning_engine.learning_core.stores import FileLearningStore, MemoryLearningStore

__all__ = ["FileLearningStore", "MemoryLearningStore"]
