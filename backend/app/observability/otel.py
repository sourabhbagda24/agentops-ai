"""OpenTelemetry wiring. Spans are always persisted to the DB for the in-app waterfall; OTel export is additive."""
from ..config import get_settings
from ..logging_setup import get_logger

log = get_logger("otel")
_tracer = None
_provider = None


def configure_otel(exporter=None, simple: bool = False):
    """Enable OTel export. `exporter` override is used by tests (InMemorySpanExporter)."""
    global _tracer, _provider
    settings = get_settings()
    from opentelemetry.sdk.resources import Resource
    from opentelemetry.sdk.trace import TracerProvider
    from opentelemetry.sdk.trace.export import BatchSpanProcessor, SimpleSpanProcessor

    if exporter is None:
        if not settings.otel_exporter_otlp_endpoint:
            return None
        from opentelemetry.exporter.otlp.proto.http.trace_exporter import OTLPSpanExporter

        exporter = OTLPSpanExporter(endpoint=settings.otel_exporter_otlp_endpoint.rstrip("/") + "/v1/traces")
    provider = TracerProvider(resource=Resource.create({"service.name": settings.otel_service_name}))
    provider.add_span_processor(SimpleSpanProcessor(exporter) if simple else BatchSpanProcessor(exporter))
    _provider = provider
    _tracer = provider.get_tracer("agentops")
    log.info("otel configured")
    return provider


def get_otel_tracer():
    return _tracer


def shutdown_otel() -> None:
    global _tracer, _provider
    if _provider is not None:
        _provider.shutdown()
    _tracer = _provider = None
