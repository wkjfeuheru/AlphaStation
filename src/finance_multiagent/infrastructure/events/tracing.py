"""OpenTelemetry spans with an allowlisted JSON log exporter for single-host deployments."""

import json
from contextlib import contextmanager
from threading import RLock
from opentelemetry import propagate, trace
from opentelemetry.sdk.trace import TracerProvider
from opentelemetry.sdk.trace.export import SimpleSpanProcessor, SpanExporter, SpanExportResult


class LogExporter(SpanExporter):
    def export(self, spans):
        for span in spans:
            data = {
                "event": "trace.span",
                "name": span.name,
                "trace_id": format(span.context.trace_id, "032x"),
                "span_id": format(span.context.span_id, "016x"),
                "parent": format(span.parent.span_id, "016x") if span.parent else None,
                "duration_ms": round((span.end_time - span.start_time) / 1e6, 2),
                "status": span.status.status_code.name,
            }
            data.update(span.attributes or {})
            print(json.dumps(data), flush=True)
        return SpanExportResult.SUCCESS


_lock = RLock()
provider = None
tracer = None


def initialize():
    global provider, tracer
    with _lock:
        if provider is None:
            provider = TracerProvider()
            provider.add_span_processor(SimpleSpanProcessor(LogExporter()))
            tracer = provider.get_tracer("finance_multiagent")


def close():
    global provider, tracer
    with _lock:
        if provider is not None:
            provider.shutdown()
            provider, tracer = None, None


def carrier():
    result = {}
    propagate.inject(result)
    return result


@contextmanager
def span(name, parent=None, **attributes):
    if tracer is None:
        raise RuntimeError("Tracing backend has not been initialized")
    ctx = propagate.extract(parent) if parent else None
    with tracer.start_as_current_span(
        name, context=ctx, attributes=attributes, record_exception=False, set_status_on_exception=False
    ) as current:
        try:
            yield current
        except Exception:
            current.set_status(trace.StatusCode.ERROR)
            raise
