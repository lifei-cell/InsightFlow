class SemanticQueryError(ValueError):
    """Raised when a request violates the semantic contract."""


class QueryExecutionError(RuntimeError):
    """Raised when a compiled read-only query cannot be executed."""
