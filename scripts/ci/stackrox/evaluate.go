// This helper builds inside the pinned Kyverno source tree.
package main

import (
	"context"
	"encoding/json"
	"fmt"
	"io"
	"os"
	"time"

	"github.com/go-logr/logr"
	policies "github.com/kyverno/api/api/policies.kyverno.io/v1beta1"
	celengine "github.com/kyverno/kyverno/pkg/cel/engine"
	"github.com/kyverno/kyverno/pkg/cel/matching"
	"github.com/kyverno/kyverno/pkg/cel/policies/vpol/compiler"
	"github.com/kyverno/kyverno/pkg/cel/policies/vpol/engine"
	exceptionvalidation "github.com/kyverno/kyverno/pkg/validation/exception"
	"github.com/kyverno/kyverno/pkg/webhooks/celexception"
	"github.com/kyverno/kyverno/pkg/webhooks/handlers"
	admission "k8s.io/api/admission/v1"
	core "k8s.io/api/core/v1"
	metav1 "k8s.io/apimachinery/pkg/apis/meta/v1"
	"k8s.io/apimachinery/pkg/runtime"
	"sigs.k8s.io/yaml"
)

type testCase struct {
	Name    string
	Request admission.AdmissionRequest
}

type result struct {
	Status   string
	Message  string
	Excepted bool
}

func check(err error) {
	if err != nil {
		fmt.Fprintln(os.Stderr, err)
		os.Exit(1)
	}
}

func load(path string, object any) {
	data, err := os.ReadFile(path)
	check(err)
	check(yaml.Unmarshal(data, object))
}

func validateExceptionAdmission(exception *policies.PolicyException) {
	raw, err := json.Marshal(exception)
	check(err)
	handler := celexception.NewHandlers(exceptionvalidation.ValidationOptions{Enabled: true, Namespace: "kyverno"})
	dryRun := true
	response := handler.Validate(context.Background(), logr.Discard(), handlers.AdmissionRequest{
		AdmissionRequest: admission.AdmissionRequest{
			Namespace: exception.Namespace,
			Name:      exception.Name,
			Operation: admission.Create,
			DryRun:    &dryRun,
			Object:    runtime.RawExtension{Raw: raw},
		},
	}, "", time.Now())
	if !response.Allowed {
		check(fmt.Errorf("PolicyException admission denied: %s", response.Result.Message))
	}
	if len(response.Warnings) != 0 {
		check(fmt.Errorf("PolicyException admission warnings: %v", response.Warnings))
	}
}

func main() {
	var guard policies.NamespacedValidatingPolicy
	var hardening policies.ValidatingPolicy
	var exception policies.PolicyException
	load(os.Args[1], &guard)
	load(os.Args[2], &hardening)
	load(os.Args[3], &exception)
	validateExceptionAdmission(&exception)
	config := []policies.ValidatingPolicyLike{&guard, &hardening}
	calculator, err := engine.NewProvider(compiler.NewCompiler(), config, []*policies.PolicyException{&exception})
	check(err)
	withoutException, err := engine.NewProvider(compiler.NewCompiler(), config, nil)
	check(err)

	namespace := func(name string) *core.Namespace {
		return &core.Namespace{ObjectMeta: metav1.ObjectMeta{Name: name}}
	}
	matcher := matching.NewMatcher()
	with := engine.NewEngine(calculator, namespace, matcher)
	without := engine.NewEngine(withoutException, namespace, matcher)
	decoder := json.NewDecoder(os.Stdin)
	writer := json.NewEncoder(os.Stdout)
	for {
		var test testCase
		err := decoder.Decode(&test)
		if err == io.EOF {
			break
		}
		check(err)
		out := map[string]map[string][]result{}
		for name, runner := range map[string]engine.Engine{"staged": with, "active": without} {
			// Use the same namespace scoping as Kyverno's admission dispatch.
			inScope := func(p policies.ValidatingPolicyLike) bool {
				return p.GetNamespace() == "" || p.GetNamespace() == test.Request.Namespace
			}
			response, err := runner.Handle(context.Background(), celengine.RequestFromAdmission(nil, test.Request), inScope)
			check(err)
			out[name] = map[string][]result{}
			for _, policy := range response.Policies {
				for _, rule := range policy.Rules {
					key := policy.Policy.GetName()
					// Kyverno also attaches exception metadata when a compensating control is refused.
					out[name][key] = append(out[name][key], result{
						Status:   string(rule.Status()),
						Message:  rule.Message(),
						Excepted: rule.Name() == "exception" && len(rule.Exceptions()) != 0,
					})
				}
			}
		}
		check(writer.Encode(map[string]any{"name": test.Name, "results": out}))
	}
}
