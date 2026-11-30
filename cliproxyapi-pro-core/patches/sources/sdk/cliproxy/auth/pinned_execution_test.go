package auth

import (
	"context"
	"net/http"
	"reflect"
	"testing"
)

func registerPinnedResultTestAuth(t *testing.T, manager *Manager, id string) *Auth {
	t.Helper()
	auth, err := manager.Register(context.Background(), &Auth{
		ID: id, Provider: "codex", Status: StatusActive,
		Metadata: map[string]any{"access_token": "token-" + id},
	})
	if err != nil {
		t.Fatal(err)
	}
	return auth
}

func TestPinnedResultCommitPreservesNativeVerification(t *testing.T) {
	manager := NewManager(nil, nil, nil)
	auth := registerPinnedResultTestAuth(t, manager, t.Name())
	ctx := context.Background()
	if verified := manager.markResult(ctx, Result{AuthID: auth.ID, Provider: auth.Provider, Model: "gpt-test", Success: true}); verified {
		t.Fatal("an incomplete response must not report native inference verification")
	}
	for _, success := range []bool{false, true} {
		current, _ := manager.GetByID(auth.ID)
		result := BindPinnedResult(current, Result{Model: "gpt-test", Success: success})
		if !success {
			result.Error = &Error{HTTPStatus: http.StatusTooManyRequests, Message: "quota"}
		}
		if !manager.MarkPinnedResult(ctx, result) {
			t.Fatalf("accepted diagnostic must report committed, success=%v", success)
		}
		current, _ = manager.GetByID(auth.ID)
		if current.InferenceVerified {
			t.Fatal("the commit receipt must not change native inference verification")
		}
	}
	if verified := manager.markResult(ctx, Result{AuthID: auth.ID, Provider: auth.Provider, Model: "gpt-test", Success: true, CompletedResponse: true}); !verified {
		t.Fatal("a completed response must retain native inference verification")
	}
	current, _ := manager.GetByID(auth.ID)
	if !current.InferenceVerified || current.Success != 3 || current.Failed != 1 {
		t.Fatalf("native result accounting changed: verified=%v successes=%d failures=%d", current.InferenceVerified, current.Success, current.Failed)
	}
}

func TestPinnedResultRejectsPolicyBindingMutation(t *testing.T) {
	for _, tc := range []struct {
		name   string
		mutate func(Result, *Auth) Result
	}{
		{"drop metadata", func(result Result, _ *Auth) Result {
			result.Options.Metadata = nil
			return result
		}},
		{"delete identity in place", func(result Result, _ *Auth) Result {
			delete(result.Options.Metadata, pinnedResultIdentityKey)
			return result
		}},
		{"delete restriction in place", func(result Result, _ *Auth) Result {
			delete(result.Options.Metadata, pinnedResultIdentityKey+".snapshot")
			return result
		}},
		{"replace identity type", func(result Result, _ *Auth) Result {
			result.Options.Metadata[pinnedResultIdentityKey] = true
			return result
		}},
		{"rebind to another credential", func(result Result, replacement *Auth) Result {
			return BindPinnedResult(replacement, result)
		}},
	} {
		t.Run(tc.name, func(t *testing.T) {
			manager := NewManager(nil, nil, nil)
			original := registerPinnedResultTestAuth(t, manager, t.Name())
			replacement := registerPinnedResultTestAuth(t, manager, t.Name()+"-other")
			result := BindPinnedResult(original, Result{Model: "gpt-test", Success: true})
			manager.SetResultPolicy(ResultPolicyFunc(func(_ context.Context, result Result) Result {
				return tc.mutate(result, replacement)
			}))
			if manager.MarkPinnedResult(context.Background(), result) {
				t.Fatal("a policy changed the original diagnostic binding")
			}
			for _, before := range []*Auth{original, replacement} {
				after, _ := manager.GetByID(before.ID)
				if !reflect.DeepEqual(before, after) {
					t.Fatalf("rejected result changed credential %q", before.ID)
				}
			}
		})
	}
}

func TestPinnedResultAllowsPolicyOutcomeClassification(t *testing.T) {
	manager := NewManager(nil, nil, nil)
	auth := registerPinnedResultTestAuth(t, manager, t.Name())
	manager.SetResultPolicy(ResultPolicyFunc(func(_ context.Context, result Result) Result {
		result.Success = false
		result.Error = &Error{HTTPStatus: http.StatusServiceUnavailable, Message: "classified failure"}
		return result
	}))
	if !manager.MarkPinnedResult(context.Background(), BindPinnedResult(auth, Result{Model: "gpt-test", Success: true})) {
		t.Fatal("classification preserving the original binding must be accepted")
	}
	current, _ := manager.GetByID(auth.ID)
	if current.Failed != 1 || current.Success != 0 {
		t.Fatalf("policy outcome was not applied: successes=%d failures=%d", current.Success, current.Failed)
	}
}

func TestPinnedResultRejectsConcurrentCredentialReplacement(t *testing.T) {
	manager := NewManager(nil, nil, nil)
	original := registerPinnedResultTestAuth(t, manager, t.Name())
	var replacement *Auth
	manager.SetResultPolicy(ResultPolicyFunc(func(_ context.Context, result Result) Result {
		replacement = registerPinnedResultTestAuth(t, manager, original.ID)
		return result
	}))
	if manager.MarkPinnedResult(context.Background(), BindPinnedResult(original, Result{Model: "gpt-test", Success: true})) {
		t.Fatal("a result for an obsolete registration must not be accepted")
	}
	current, _ := manager.GetByID(original.ID)
	if replacement == nil || replacement.RegistrationEpoch == original.RegistrationEpoch || !reflect.DeepEqual(replacement, current) {
		t.Fatal("old result changed the replacement credential")
	}
}

func TestPinnedResultRejectsNewerRestrictions(t *testing.T) {
	manager := NewManager(nil, nil, nil)
	auth := registerPinnedResultTestAuth(t, manager, t.Name())
	result := BindPinnedResult(auth, Result{Model: "gpt-test", Success: true})
	manager.MarkResult(context.Background(), Result{AuthID: auth.ID, Provider: auth.Provider, Model: "gpt-test", Error: &Error{HTTPStatus: http.StatusTooManyRequests, Message: "new failure"}})
	before, _ := manager.GetByID(auth.ID)
	if manager.MarkPinnedResult(context.Background(), result) {
		t.Fatal("an old success must not clear a newer restriction")
	}
	after, _ := manager.GetByID(auth.ID)
	if !reflect.DeepEqual(before, after) {
		t.Fatal("rejected result changed newer restriction or accounting")
	}
}

func TestPinnedResultReceiptRejectsUnrelatedNestedResult(t *testing.T) {
	manager := NewManager(nil, nil, nil)
	auth := registerPinnedResultTestAuth(t, manager, t.Name())
	other := registerPinnedResultTestAuth(t, manager, t.Name()+"-other")
	manager.SetResultPolicy(ResultPolicyFunc(func(ctx context.Context, result Result) Result {
		manager.SetResultPolicy(nil)
		manager.MarkResult(ctx, Result{AuthID: other.ID, Provider: other.Provider, Model: "gpt-test", Success: true})
		result.Options.Metadata = nil
		return result
	}))
	if manager.MarkPinnedResult(context.Background(), BindPinnedResult(auth, Result{Model: "gpt-test", Success: true})) {
		t.Fatal("an unrelated nested result must not satisfy this diagnostic's receipt")
	}
	current, _ := manager.GetByID(auth.ID)
	if !reflect.DeepEqual(auth, current) {
		t.Fatal("rejected diagnostic changed the bound credential")
	}
	current, _ = manager.GetByID(other.ID)
	if current.Success != 1 {
		t.Fatal("fixture did not commit the unrelated result")
	}
}

func TestPinnedResultReceiptRejectsSameBindingNestedResult(t *testing.T) {
	for _, rejection := range []string{"empty auth ID", "drop metadata", "newer restriction"} {
		t.Run(rejection, func(t *testing.T) {
			manager := NewManager(nil, nil, nil)
			auth := registerPinnedResultTestAuth(t, manager, t.Name())
			manager.SetResultPolicy(ResultPolicyFunc(func(ctx context.Context, result Result) Result {
				manager.SetResultPolicy(nil)
				nested := result
				nested.Success = false
				nested.Error = &Error{HTTPStatus: http.StatusTooManyRequests, Message: "nested failure"}
				manager.MarkResult(ctx, nested)
				switch rejection {
				case "empty auth ID":
					result.AuthID = ""
				case "drop metadata":
					result.Options.Metadata = nil
				}
				return result
			}))
			if manager.MarkPinnedResult(context.Background(), BindPinnedResult(auth, Result{Model: "gpt-test", Success: true})) {
				t.Fatal("a nested failure must not acknowledge the rejected outer success")
			}
			current, _ := manager.GetByID(auth.ID)
			if current.Success != 0 || current.Failed != 1 || current.ModelStates["gpt-test"] == nil {
				t.Fatal("fixture must retain only the nested failure and its restriction")
			}
		})
	}
}
