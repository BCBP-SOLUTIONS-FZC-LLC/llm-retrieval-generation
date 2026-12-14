// Package main is the ingest process (LLD §3, §8.1): it receives the AI
// team's usage feed from gateway-usage-q in batches and counts it on the
// usage_system pool, with the quota events of each batch in the same
// transaction. It serves /livez and /readyz (pool and SQS) on HTTP_PORT and
// /metrics on METRICS_PORT.
package main

import (
	"context"
	"errors"
	"fmt"
	"net/http"
	"os"
	"os/signal"
	"strings"
	"syscall"
	"time"

	"github.com/gin-gonic/gin"

	eventcfg "github.com/BCBP-SOLUTIONS-FZC-LLC/platform-events/v2/pkg/config"
	"github.com/BCBP-SOLUTIONS-FZC-LLC/platform-events/v2/pkg/events"
	"github.com/BCBP-SOLUTIONS-FZC-LLC/platform-gincommon/v2/pkg/gincommon"
	"github.com/BCBP-SOLUTIONS-FZC-LLC/platform-gincommon/v2/pkg/logger"
	"github.com/BCBP-SOLUTIONS-FZC-LLC/platform-pgcommon/v2/pkg/pgmetrics"

	"github.com/BCBP-SOLUTIONS-FZC-LLC/commercial-usage-metering-service/internal/adapter/inbound/feed"
	httpadapter "github.com/BCBP-SOLUTIONS-FZC-LLC/commercial-usage-metering-service/internal/adapter/inbound/http"
	"github.com/BCBP-SOLUTIONS-FZC-LLC/commercial-usage-metering-service/internal/adapter/outbound/eventbus"
	"github.com/BCBP-SOLUTIONS-FZC-LLC/commercial-usage-metering-service/internal/adapter/outbound/metrics"
	"github.com/BCBP-SOLUTIONS-FZC-LLC/commercial-usage-metering-service/internal/adapter/outbound/postgres"
	"github.com/BCBP-SOLUTIONS-FZC-LLC/commercial-usage-metering-service/internal/adapter/outbound/postgres/syspool"
	"github.com/BCBP-SOLUTIONS-FZC-LLC/commercial-usage-metering-service/internal/core/domain"
	"github.com/BCBP-SOLUTIONS-FZC-LLC/commercial-usage-metering-service/internal/core/service"
	"github.com/BCBP-SOLUTIONS-FZC-LLC/commercial-usage-metering-service/internal/envx"
)

var buildVersion = "dev"

const (
	serviceName  = "commercial-usage-metering"
	drainTimeout = 30 * time.Second
)

// required: the queue and the cross-tenant DSN (LLD §12).
var required = []string{"GATEWAY_USAGE_QUEUE_URL", "DATABASE_SYSTEM_URL"}

func main() {
	if missing := envx.Missing(required...); len(missing) > 0 {
		fmt.Fprintf(os.Stderr, "startup aborted: required env vars not set: %s\n", strings.Join(missing, ", "))
		os.Exit(1)
	}
	if err := run(); err != nil {
		fmt.Fprintln(os.Stderr, "ingest: "+err.Error())
		os.Exit(1)
	}
}

func run() error {
	appEnv := envx.AppEnv()
	if !envx.DevLike(appEnv) {
		gin.SetMode(gin.ReleaseMode)
	}
	log, err := logger.NewLogger(envx.LoggerEnv(appEnv))
	if err != nil {
		return fmt.Errorf("init logger: %w", err)
	}
	cfg := gincommon.Config{
		Logger: log, ServiceName: envx.String("SERVICE_NAME", serviceName),
		BuildVersion: envx.String("BUILD_VERSION", buildVersion), Domain: "commercial",
		Environment: appEnv, RequestTimeout: 10 * time.Second,
	}
	shutdownTracing, err := gincommon.InitTracingWithConfig(gincommon.TracingConfig{
		ServiceName: cfg.ServiceName, BuildVersion: cfg.BuildVersion, Domain: cfg.Domain, Environment: appEnv, Logger: log,
	})
	if err != nil {
		return fmt.Errorf("init tracing: %w", err)
	}
	_ = gincommon.ObservabilityMiddlewares(cfg)
	metrics.Register()
	// platform_queue_depth / platform_dlq_depth (UsageMeteringDLQNotEmpty):
	// without InitMetrics every platform-events recording is a no-op.
	evWarnings, err := events.InitMetrics(events.MetricsIdentityFromLabels(gincommon.MetricsConstLabels()), gincommon.MetricsRegisterer())
	for _, w := range evWarnings {
		log.Warn("platform-events metric disabled", map[string]interface{}{"metric": w.Metric, "error": w.Error()})
	}
	if err != nil {
		return fmt.Errorf("init platform-events metrics: %w", err)
	}
	if _, err := pgmetrics.InitWithIdentity(pgmetrics.IdentityFromLabels(gincommon.MetricsConstLabels()), gincommon.MetricsRegisterer()); err != nil {
		return fmt.Errorf("init pgcommon metrics: %w", err)
	}

	taskClasses, err := envx.StringMap("TASK_CLASS_MAP")
	if err != nil {
		return err
	}
	ctx := context.Background()

	openCtx, cancelOpen := context.WithTimeout(ctx, 15*time.Second)
	pool, err := syspool.New(openCtx, postgres.EnvStatementTimeout, 5*time.Second, log)
	cancelOpen()
	if err != nil {
		return fmt.Errorf("open system pool: %w", err)
	}

	validator, err := eventbus.NewValidator()
	if err != nil {
		return err
	}
	ingest := service.NewIngestService(
		postgres.NewTxRunner(pool), postgres.IngestStore{},
		eventbus.NewPublisher(validator, "ingest", gincommon.SpanTraceID), eventbus.IDs{}, metrics.Ingest{},
		service.IngestConfig{
			WarningPct:  envx.Int("QUOTA_WARNING_PCT", domain.DefaultWarningPct),
			QuotaEvents: envx.Bool("FEATURE_QUOTA_EVENTS", true),
		})

	// The consumer, its DLQ forwarding, the inbox and the queue probe are
	// platform-events': it builds its own SQS clients from the region and
	// endpoint, so this binary does not import the SQS SDK.
	sqsEnv := eventcfg.LoadSQS()
	eventcfg.LogWarningsTo(log, sqsEnv.Warnings)
	sqsEnv.QueueURL = strings.TrimSpace(os.Getenv("GATEWAY_USAGE_QUEUE_URL"))
	if sqsEnv.MaxReceiveCount == 0 {
		sqsEnv.MaxReceiveCount = envx.Int("SQS_MAX_RECEIVE_COUNT", 4)
	}
	sqsEnv.Concurrency = envx.Int("INGEST_WORKERS", 2)
	// The feed's earlier defaults, kept: region ap-south-1 and a 60 s
	// visibility window for a batch in flight.
	if os.Getenv("AWS_REGION") == "" && os.Getenv("AWS_DEFAULT_REGION") == "" {
		sqsEnv.Region = "ap-south-1"
	}
	if os.Getenv("SQS_VISIBILITY_TIMEOUT") == "" {
		sqsEnv.VisibilityTimeout = 60 * time.Second
	}
	sqsCfg := eventcfg.SQSConfigFromEnv(sqsEnv, log)
	queueURL := sqsCfg.QueueURL
	dlq, err := events.NewSQSDLQPublisher(events.DLQConfig{
		Region: sqsCfg.Region, EndpointURL: sqsCfg.EndpointURL, ConsumerName: cfg.ServiceName + "-ingest", Logger: log,
	})
	if err != nil {
		return fmt.Errorf("DLQ publisher: %w", err)
	}
	if _, err := dlq.ResolveDLQ(ctx, queueURL); err != nil {
		return fmt.Errorf("gateway-usage-q has no usable DLQ (RedrivePolicy): %w", err)
	}
	inspector, err := events.NewQueueInspector(events.QueueInspectorConfig{Region: sqsCfg.Region, EndpointURL: sqsCfg.EndpointURL})
	if err != nil {
		return fmt.Errorf("queue inspector: %w", err)
	}
	inbox, err := postgres.NewIdempotencyRepository(pool, feed.Queue)
	if err != nil {
		return err
	}

	classes := make([]string, 0, len(taskClasses))
	for _, c := range taskClasses {
		classes = append(classes, c)
	}
	metrics.SetTaskClasses(classes)

	host, _ := os.Hostname()
	obs := &progressObserver{Observer: metrics.Ingest{}, tx: postgres.NewTxRunner(pool), store: postgres.IngestProgressStore{},
		consumer: envx.String("HOSTNAME", host), every: 5 * time.Second, now: time.Now}
	handler := feed.NewHandler(feed.Config{
		Policy: domain.IngestPolicy{
			MaxFutureSkew: envx.Duration("MAX_FUTURE_SKEW", 300*time.Second),
			// A record whose period ended before the late-record window (+ a day) can
			// no longer be re-closed: it would open an old period and fill the default
			// partition. The same window the close uses.
			LateWindow:   envx.Duration("LATE_RECORD_REVISION_WINDOW", 336*time.Hour),
			RequirePayer: envx.Bool("INGEST_REQUIRE_PAYER", false),
			TaskClassMap: taskClasses,
		},
	}, inbox, ingest, obs, log)
	opts := append(eventcfg.SQSConsumerOptions(sqsEnv),
		events.WithConsumerCodec(events.GlueDecodeCodec{}),
		events.WithDLQForwarding(dlq),
		events.WithPollObserver(handler.PollObserver))
	consumer, err := events.NewSQSBatchConsumer(sqsCfg, handler.HandleBatch, opts...)
	if err != nil {
		return fmt.Errorf("usage-feed consumer: %w", err)
	}

	router := httpadapter.NewRouter(httpadapter.RouterConfig{
		GinConfig: cfg,
		Readiness: map[string]httpadapter.Pinger{
			"postgres": postgres.Pinger{Pool: pool},
			"sqs":      httpadapter.PingerFunc(func(ctx context.Context) error { return inspector.Health(ctx, queueURL) }),
		},
	})
	srv := &http.Server{Addr: ":" + envx.String("HTTP_PORT", "8080"), Handler: router.Handler(), ReadHeaderTimeout: 5 * time.Second}
	metricsMux := http.NewServeMux()
	metricsMux.Handle("/metrics", gincommon.MetricsHandler())
	metricsSrv := &http.Server{Addr: ":" + envx.String("METRICS_PORT", "9090"), Handler: metricsMux, ReadHeaderTimeout: 5 * time.Second}
	for _, s := range []*http.Server{srv, metricsSrv} {
		go func() {
			if err := s.ListenAndServe(); err != nil && !errors.Is(err, http.ErrServerClosed) {
				log.Error("http server error", map[string]interface{}{"addr": s.Addr, "error": err.Error()})
			}
		}()
	}

	// A consumer that stops while the process lives would leave /livez and
	// /readyz green and count nothing: fail the process so it restarts.
	consumerDone := make(chan error, 1)
	go func() {
		err := consumer.Start(ctx)
		if err != nil {
			log.Error("usage-feed consumer stopped", map[string]interface{}{"error": err.Error()})
		}
		consumerDone <- err
	}()
	log.Info("ingest started", map[string]interface{}{"queue": queueURL, "version": cfg.BuildVersion})

	quit := make(chan os.Signal, 1)
	signal.Notify(quit, syscall.SIGINT, syscall.SIGTERM)
	var consumerErr error
	select {
	case <-quit:
	case err := <-consumerDone:
		consumerErr = fmt.Errorf("usage-feed consumer stopped: %v", err)
	}
	log.Info("ingest: draining", nil)
	_ = consumer.Stop() // in-flight batches commit or roll back first
	sdCtx, cancel := context.WithTimeout(context.Background(), drainTimeout)
	defer cancel()
	_ = srv.Shutdown(sdCtx)
	_ = metricsSrv.Shutdown(sdCtx)
	if err := pool.DrainAndClose(sdCtx); err != nil {
		log.Error("pool drain error", map[string]interface{}{"error": err.Error()})
	}
	shutdownTracing()
	if err := gincommon.Shutdown(log); err != nil && consumerErr == nil {
		return err
	}
	return consumerErr
}
