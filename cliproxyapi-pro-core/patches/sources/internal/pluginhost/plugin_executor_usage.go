package pluginhost

import (
	"context"
	"net/http"

	"github.com/router-for-me/CLIProxyAPI/v7/internal/logging"
	"github.com/router-for-me/CLIProxyAPI/v7/internal/runtime/executor/helps"
	sdktranslator "github.com/router-for-me/CLIProxyAPI/v7/sdk/translator"
)

func pluginExecutorUsageContext(ctx context.Context, headers http.Header) context.Context {
	logging.SetResponseHeaders(ctx, headers)
	if len(headers) == 0 || len(logging.GetResponseHeaders(ctx)) > 0 {
		return ctx
	}
	ctx = logging.WithResponseHeadersHolder(ctx)
	logging.SetResponseHeaders(ctx, headers)
	return ctx
}

func pluginExecutorUsageFormat(prepared preparedExecutorCall) sdktranslator.Format {
	if prepared.requestedFormat != "" {
		return prepared.requestedFormat
	}
	return prepared.outputFormat
}

type pluginExecutorEmptyStreamError struct{}

func (pluginExecutorEmptyStreamError) Error() string {
	return "plugin executor stream closed before first payload"
}
func (pluginExecutorEmptyStreamError) StatusCode() int { return http.StatusBadGateway }

// Non-streaming plugin responses are parsed before host translation. The
// reporter's format was configured from prepared.outputFormat at dispatch.
func observePluginResponseModel(reporter *helps.UsageReporter, payload []byte) {
	if reporter == nil {
		return
	}
	reporter.ObserveResponseModel(payload)
}
