package chat_completions

import (
	"testing"

	"github.com/MoeForge/moego/ojson"
)

func TestConvertOpenAIRequestToCodexTrimmedUltraFast(t *testing.T) {
	output, err := ConvertOpenAIRequestToCodex("gpt-5.6", []byte(`{"model":"gpt-5.6","messages":[],"service_tier":" ULTRAFAST "}`), true)
	if err != nil {
		t.Fatal(err)
	}
	if got := ojson.GetBytes(output, "service_tier").String(); got != "ultrafast" {
		t.Fatalf("service_tier = %q, want ultrafast", got)
	}
}
