dispatch := run
run = func(ctx context.Context) error {
	if !toppedUp.Load() {
		return dispatch(ctx)
	}
	hint, ok := cliproxyauth.GetAntigravityCreditsHintForAuth(registered)
	err := dispatch(ctx)
	t.Run("post_top_up_cooldown", func(t *testing.T) {
		if !ok || !hint.Known || !hint.Available || hint.CreditAmount != 2516 {
			t.Errorf("balance before post-top-up request = %#v (ok=%t), want 2516 available credits", hint, ok)
		}
		var refusal interface{ StatusCode() int }
		if !errors.As(err, &refusal) || refusal.StatusCode() != http.StatusTooManyRequests ||
			ojson.Get(err.Error(), "error.code").String() != "model_cooldown" ||
			!strings.Contains(ojson.Get(err.Error(), "error.last_upstream_error").String(), "Insufficient Google One AI credits balance.") {
			t.Errorf("post-top-up request error = %v, want 429 model_cooldown with original denial", err)
		}
		if got := generateCalls.Load(); got != 1 {
			t.Errorf("inference HTTP calls after top-up = %d, want 1", got)
		}
	})
	return err
}
