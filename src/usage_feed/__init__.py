"""The usage feed's forwarder: Gateway trace spans in, per-call usage records out (CD-11, CD-57).

A separate process from the API. The Gateway exports spans to an OpenTelemetry Collector with a
disk-backed queue; the collector posts them here as OTLP/JSON; this package turns each model-call
span into one usage record and publishes it to SNS for Usage & Metering. Nothing here touches the
service's databases or its domain.
"""
