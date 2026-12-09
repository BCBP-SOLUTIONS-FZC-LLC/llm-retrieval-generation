// Package main is the migrate Job (LLD §4.4, §13.1, §19.1): it applies the platform
// library schemas and the domain migrations once per release, as usage_migrate
// over the direct DSN, from the Helm pre-install / pre-upgrade hook.
package main

import (
	"context"
	"fmt"
	"os"
	"strings"
	"time"

	"github.com/BCBP-SOLUTIONS-FZC-LLC/platform-gincommon/v2/pkg/logger"
	"github.com/BCBP-SOLUTIONS-FZC-LLC/platform-pgcommon/v2/pkg/pgcommon"

	"github.com/BCBP-SOLUTIONS-FZC-LLC/commercial-usage-metering-service/internal/adapter/outbound/postgres"
)

const migrateTimeout = 10 * time.Minute

func main() {
	os.Exit(run())
}

func run() int {
	env := strings.ToLower(strings.TrimSpace(os.Getenv("APP_ENV")))
	logEnv := env
	switch env {
	case "", "local", "dev", "test":
		logEnv = "dev"
	}
	log, err := logger.NewLogger(logEnv)
	if err != nil {
		fmt.Fprintln(os.Stderr, "init logger: "+err.Error())
		return 1
	}
	// Strict: never the app DSN, which addresses PgBouncer and a role without DDL rights.
	dsn, err := pgcommon.MigrationDSNFromEnvStrict()
	if err != nil {
		log.Error(err.Error(), nil)
		return 1
	}
	ctx, cancel := context.WithTimeout(context.Background(), migrateTimeout)
	defer cancel()
	log.Info("schema migration starting", nil)
	if err := postgres.MigrateSchema(ctx, dsn, log); err != nil {
		log.Error("schema migration failed", map[string]interface{}{"error": err.Error()})
		return 1
	}
	log.Info("schema migration complete", nil)
	return 0
}
