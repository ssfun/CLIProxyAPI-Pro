package pluginhost

import (
	"context"
	"io"
	"net/http"
	"testing"

	coreauth "github.com/router-for-me/CLIProxyAPI/v7/sdk/cliproxy/auth"
	coreexecutor "github.com/router-for-me/CLIProxyAPI/v7/sdk/cliproxy/executor"
	coreusage "github.com/router-for-me/CLIProxyAPI/v7/sdk/cliproxy/usage"
	"github.com/router-for-me/CLIProxyAPI/v7/sdk/pluginapi"
	sdktranslator "github.com/router-for-me/CLIProxyAPI/v7/sdk/translator"
)

// This contract accompanies the native delivery-aware adapter layout. Earlier
// upstream adapters settle at producer EOF and do not implement this lifecycle.
func TestPluginExecutorDeliveryKeepsModelAuditAndUsage(t *testing.T) {
	for _, tc := range []struct {
		name        string
		deliveryErr error
		wantFailed  bool
	}{
		{name: "delivered"},
		{name: "canceled after terminal", deliveryErr: context.Canceled},
		{name: "delivery failed", deliveryErr: io.ErrClosedPipe, wantFailed: true},
	} {
		t.Run(tc.name, func(t *testing.T) {
			recorder := &pluginExecutorUsageRecorder{records: make(chan coreusage.Record, 4)}
			coreusage.RegisterNamedPlugin("plugin-delivery-audit", recorder)
			defer coreusage.UnregisterNamedPlugin("plugin-delivery-audit", recorder)
			chunks := make(chan pluginapi.ExecutorStreamChunk, 2)
			chunks <- pluginapi.ExecutorStreamChunk{Payload: []byte("event: response.completed\ndata: {\"type\":\"response.completed\",\"response\":{\"model\":\"served-")}
			chunks <- pluginapi.ExecutorStreamChunk{Payload: []byte("model\",\"usage\":{\"input_tokens\":4,\"output_tokens\":6,\"total_tokens\":10}}}\n\n")}
			close(chunks)
			host := newHostWithRecords(normalizeTestCapabilityRecord(capabilityRecord{id: "delivery-audit"}))
			adapter := newCurrentExecutorAdapterForTest(host, "delivery-audit", &fakeExecutor{
				identifier: "plugin-provider",
				executeStream: func(context.Context, pluginapi.ExecutorRequest) (pluginapi.ExecutorStreamResponse, error) {
					return pluginapi.ExecutorStreamResponse{
						Headers: http.Header{"X-Plugin-Audit": []string{"delivery"}},
						Chunks:  chunks,
					}, nil
				},
			}, []sdktranslator.Format{sdktranslator.FormatOpenAIResponse}, []sdktranslator.Format{sdktranslator.FormatOpenAIResponse})
			deliveryCtx, finishDelivery := coreusage.WithStreamDelivery(context.Background())
			defer finishDelivery(context.Canceled)
			ctx, cancel := context.WithCancel(deliveryCtx)
			defer cancel()
			result, err := adapter.ExecuteStream(ctx, &coreauth.Auth{ID: "delivery-auth"}, coreexecutor.Request{
				Model: "requested-model", Format: sdktranslator.FormatOpenAIResponse,
				Payload: []byte(`{"model":"requested-model","stream":true}`),
			}, coreexecutor.Options{
				SourceFormat: sdktranslator.FormatOpenAIResponse, ResponseFormat: sdktranslator.FormatOpenAIResponse,
				Stream: true,
			})
			if err != nil {
				t.Fatal(err)
			}
			for chunk := range result.Chunks {
				if chunk.Err != nil {
					t.Fatalf("stream chunk error = %v", chunk.Err)
				}
			}
			if result.Headers.Get("X-Plugin-Audit") != "delivery" {
				t.Fatalf("stream response headers = %#v", result.Headers)
			}

			// Drain the usage queue through a sentinel, so early publication cannot
			// hide behind asynchronous dispatch before the consumer acknowledges EOF.
			assertPluginDeliveryUsageBarrier(t, recorder.records, "before-delivery")
			finishDelivery(tc.deliveryErr)
			if tc.deliveryErr == context.Canceled {
				cancel()
			}
			record := waitForPluginExecutorUsage(t, recorder.records)
			if record.Failed != tc.wantFailed || record.Model != "requested-model" || record.UpstreamModel != "requested-model" || record.ResponseModel != "served-model" || record.ModelMatchStatus != "mismatch" {
				t.Fatalf("delivery model audit = %+v", record)
			}
			if record.Detail.InputTokens != 4 || record.Detail.OutputTokens != 6 || record.Detail.TotalTokens != 10 {
				t.Fatalf("delivery usage = %+v", record.Detail)
			}
			if record.ResponseHeaders.Get("X-Plugin-Audit") != "delivery" {
				t.Fatalf("usage response headers = %#v", record.ResponseHeaders)
			}
			if tc.wantFailed && record.Fail.Body != io.ErrClosedPipe.Error() {
				t.Fatalf("delivery failure = %+v", record.Fail)
			}
			assertPluginDeliveryUsageBarrier(t, recorder.records, "after-delivery")
		})
	}
}

func assertPluginDeliveryUsageBarrier(t *testing.T, records <-chan coreusage.Record, marker string) {
	t.Helper()
	coreusage.PublishRecord(context.Background(), coreusage.Record{Provider: "plugin-provider", Model: marker})
	if record := waitForPluginExecutorUsage(t, records); record.Model != marker {
		t.Fatalf("unexpected usage before %s barrier: %+v", marker, record)
	}
}
