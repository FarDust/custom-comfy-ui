"""Typed failures. Every one is an explicit nonzero exit at the CLI."""


class InpaintError(Exception):
    """Base class for all expected failures."""


class WorkflowError(InpaintError):
    """The workflow file is malformed or lacks a required titled node."""


class MissingDependencyError(InpaintError):
    """The server lacks a node class or a model file the workflow needs."""


class ServerError(InpaintError):
    """The ComfyUI HTTP API failed or returned an unusable response."""


class ExecutionError(InpaintError):
    """ComfyUI accepted the prompt but execution failed or timed out."""


class AdmissionSourceError(InpaintError):
    """The host reading needed to admit a job is missing or unreadable.

    Admission never defaults to "admit" when the measurement fails.
    """


class AdmissionRefusedError(InpaintError):
    """The host is below an admission threshold; the job was not submitted."""
