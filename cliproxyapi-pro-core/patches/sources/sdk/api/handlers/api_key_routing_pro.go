package handlers

import (
	"context"
	"errors"
	"fmt"
	"net/http"
	"strings"

	"github.com/MoeForge/moego/ojson"
	"github.com/router-for-me/CLIProxyAPI/v7/internal/interfaces"
	"github.com/router-for-me/CLIProxyAPI/v7/internal/pro/apikeypolicy"
	"github.com/router-for-me/CLIProxyAPI/v7/internal/thinking"
	"github.com/router-for-me/CLIProxyAPI/v7/internal/util"
)

func applyAPIKeyModelPolicy(h *BaseAPIHandler, ctx context.Context, modelName string, rawJSON []byte) (context.Context, string, []byte, *interfaces.ErrorMessage) {
	decision, configured := apikeypolicy.DecisionFromContext(ctx)
	if !configured {
		return ctx, modelName, rawJSON, nil
	}
	// A Profile's exact alias contract wins over the host-wide auto resolver.
	// Passthrough keeps the upstream order unchanged; profile requests first
	// apply their exact mapping and only resolve an unmapped auto model.
	parsed := thinking.ParseSuffix(modelName)
	profileOwnsMapping := decision.Mode == apikeypolicy.ModeProfile && (decision.HasExactModelMapping(modelName) || (parsed.HasSuffix && decision.HasExactModelMapping(parsed.ModelName)))
	if profileOwnsMapping {
		effectiveModel, errApply := decision.ApplyModel(modelName)
		if errApply != nil {
			return ctx, "", nil, apiKeyPolicyExecutionError(errApply)
		}
		ctx = apikeypolicy.WithDecision(ctx, decision.WithModels(modelName, effectiveModel))
		if effectiveModel == modelName || len(rawJSON) == 0 {
			return ctx, effectiveModel, rawJSON, nil
		}
		doc := ojson.NewDoc(rawJSON)
		if errSet := doc.Set("model", effectiveModel); errSet != nil {
			return ctx, "", nil, apiKeyPolicyExecutionError(apikeypolicy.ErrUnavailable)
		}
		return ctx, effectiveModel, doc.Bytes(), nil
	}
	resolvedModel := modelName
	homeEnabled := h != nil && h.AuthManager != nil && h.AuthManager.HomeEnabled()
	if parsed.ModelName == "auto" && !homeEnabled {
		resolvedBase := util.ResolveAutoModel(parsed.ModelName)
		if parsed.HasSuffix {
			resolvedModel = fmt.Sprintf("%s(%s)", resolvedBase, parsed.RawSuffix)
		} else {
			resolvedModel = resolvedBase
		}
	} else if !homeEnabled {
		resolvedModel = util.ResolveAutoModel(modelName)
	}
	effectiveModel, errApply := decision.ApplyModel(resolvedModel)
	if errApply != nil {
		return ctx, "", nil, apiKeyPolicyExecutionError(errApply)
	}
	ctx = apikeypolicy.WithDecision(ctx, decision.WithModels(modelName, effectiveModel))
	if effectiveModel == modelName || len(rawJSON) == 0 {
		return ctx, effectiveModel, rawJSON, nil
	}
	doc := ojson.NewDoc(rawJSON)
	if errSet := doc.Set("model", effectiveModel); errSet != nil {
		return ctx, "", nil, apiKeyPolicyExecutionError(apikeypolicy.ErrUnavailable)
	}
	return ctx, effectiveModel, doc.Bytes(), nil
}

func applyAPIKeyRoutedModelPolicy(ctx context.Context, modelName string, rawJSON []byte, routeDecision *modelRouteDecision) (context.Context, string, []byte, *interfaces.ErrorMessage) {
	if routeDecision == nil || routeDecision.Provider == "" || strings.TrimSpace(routeDecision.Model) == "" {
		return ctx, modelName, rawJSON, nil
	}
	decision, configured := apikeypolicy.DecisionFromContext(ctx)
	if !configured {
		return ctx, modelName, rawJSON, nil
	}
	effectiveModel, errApply := decision.ValidateEffectiveModel(routeDecision.Model)
	if errApply != nil {
		return ctx, "", nil, apiKeyPolicyExecutionError(errApply)
	}
	routeDecision.Model = effectiveModel
	attribution := decision.UsageAttribution()
	ctx = apikeypolicy.WithDecision(ctx, decision.WithModels(attribution.RequestedModel, effectiveModel))
	if len(rawJSON) == 0 {
		return ctx, modelName, rawJSON, nil
	}
	doc := ojson.NewDoc(rawJSON)
	if errSet := doc.Set("model", effectiveModel); errSet != nil {
		return ctx, "", nil, apiKeyPolicyExecutionError(apikeypolicy.ErrUnavailable)
	}
	return ctx, modelName, doc.Bytes(), nil
}

func applyAPIKeyProviderPolicy(ctx context.Context, providers []string) ([]string, *interfaces.ErrorMessage) {
	decision, configured := apikeypolicy.DecisionFromContext(ctx)
	if !configured {
		return providers, nil
	}
	filtered, errFilter := decision.FilterProviders(providers)
	if errFilter != nil {
		return nil, apiKeyPolicyExecutionError(errFilter)
	}
	return filtered, nil
}

func admitAPIKeyQuota(ctx context.Context) (context.Context, *interfaces.ErrorMessage) {
	admitted, err := apikeypolicy.AdmitQuotaTurn(ctx)
	if err != nil {
		return ctx, apiKeyPolicyExecutionError(err)
	}
	return admitted, nil
}

func requireAPIKeyExecutionProvider(ctx context.Context, provider string) *interfaces.ErrorMessage {
	decision, configured := apikeypolicy.DecisionFromContext(ctx)
	if !configured {
		return nil
	}
	if errAllowed := decision.AllowsProvider(provider); errAllowed != nil {
		return apiKeyPolicyExecutionError(errAllowed)
	}
	return nil
}

func apiKeyPolicyExecutionError(err error) *interfaces.ErrorMessage {
	status := http.StatusServiceUnavailable
	code := "api_key_policy_unavailable"
	message := "API key policy is unavailable"
	errorType := "server_error"
	if quotaErr, ok := err.(*apikeypolicy.QuotaExceededError); ok {
		status = http.StatusTooManyRequests
		code = "api_key_quota_exceeded"
		message = quotaErr.Error()
		errorType = "permission_error"
	} else if policyErr, ok := err.(*apikeypolicy.PolicyError); ok {
		status = http.StatusForbidden
		code = policyErr.Code
		message = policyErr.Message
		errorType = "permission_error"
	}
	body := ojson.NewDocString(`{"error":{"message":"","type":"","code":""}}`)
	_ = body.Set("error.message", message)
	_ = body.Set("error.type", errorType)
	_ = body.Set("error.code", code)
	return &interfaces.ErrorMessage{StatusCode: status, Error: errors.New(body.String())}
}
