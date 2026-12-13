package main

import (
	"context"
	"encoding/json"
	"fmt"
	"io"
	"os"

	apps "k8s.io/api/apps/v1"
	core "k8s.io/api/core/v1"
	metav1 "k8s.io/apimachinery/pkg/apis/meta/v1"
	"k8s.io/apimachinery/pkg/runtime/schema"
	"k8s.io/apiserver/pkg/admission"
	"k8s.io/client-go/informers"
	"k8s.io/client-go/kubernetes/fake"
	appsdefaults "k8s.io/kubernetes/pkg/apis/apps/v1"
	internal "k8s.io/kubernetes/pkg/apis/core"
	coredefaults "k8s.io/kubernetes/pkg/apis/core/v1"
	daemon "k8s.io/kubernetes/pkg/controller/daemon/util"
	"k8s.io/kubernetes/plugin/pkg/admission/priority"
	"k8s.io/kubernetes/plugin/pkg/admission/serviceaccount"
	"k8s.io/pod-security-admission/api"
	"k8s.io/pod-security-admission/policy"
)

func check(err error) {
	if err != nil {
		panic(err)
	}
}

func main() {
	decoder := json.NewDecoder(os.Stdin)
	writer := json.NewEncoder(os.Stdout)
	psa, err := policy.NewEvaluator(policy.DefaultChecks())
	check(err)
	for {
		var document json.RawMessage
		if err := decoder.Decode(&document); err == io.EOF {
			return
		} else {
			check(err)
		}
		var metadata metav1.TypeMeta
		check(json.Unmarshal(document, &metadata))
		switch metadata.Kind {
		case "DaemonSet":
			var ds apps.DaemonSet
			check(json.Unmarshal(document, &ds))
			appsdefaults.SetObjectDefaults_DaemonSet(&ds)
			externalPodSpec(&ds.Spec.Template.Spec)
			verifyPSA(psa, &ds.Spec.Template, false)
			check(writer.Encode(ds))
			template := daemon.CreatePodTemplate(ds.Spec.Template, nil, "abcd1234")
			template.Spec.Affinity = daemon.ReplaceDaemonSetPodNodeNameNodeAffinity(template.Spec.Affinity, "qualification-node")
			check(writer.Encode(pod(template, ds.Name, ds.Namespace, apps.SchemeGroupVersion.WithKind("DaemonSet"))))
		case "Deployment":
			var deploy apps.Deployment
			check(json.Unmarshal(document, &deploy))
			appsdefaults.SetObjectDefaults_Deployment(&deploy)
			externalPodSpec(&deploy.Spec.Template.Spec)
			verifyPSA(psa, &deploy.Spec.Template, true)
			check(writer.Encode(deploy))
			check(writer.Encode(pod(deploy.Spec.Template, deploy.Name+"-abcd1234", deploy.Namespace, apps.SchemeGroupVersion.WithKind("ReplicaSet"))))
		}
	}
}

func verifyPSA(psa policy.Evaluator, template *core.PodTemplateSpec, allowed bool) {
	result := policy.AggregateCheckResults(psa.EvaluatePod(api.LevelVersion{Level: api.LevelRestricted, Version: api.MajorMinorVersion(1, 34)}, &template.ObjectMeta, &template.Spec))
	if result.Allowed != allowed {
		panic(fmt.Sprintf("unexpected restricted PSA result for %q: %v", template.Labels["app"], result))
	}
}

func pod(template core.PodTemplateSpec, owner, namespace string, gvk schema.GroupVersionKind) core.Pod {
	ref := metav1.NewControllerRef(&metav1.ObjectMeta{Name: owner, UID: "5ff215e8-4ff3-4076-8312-a4605f6334a7"}, gvk)
	result := core.Pod{
		TypeMeta: metav1.TypeMeta{APIVersion: "v1", Kind: "Pod"},
		ObjectMeta: metav1.ObjectMeta{
			Name: owner + "-abcde", Namespace: namespace, GenerateName: owner + "-", Labels: template.Labels,
			Annotations: template.Annotations, OwnerReferences: []metav1.OwnerReference{*ref},
		},
		Spec: template.Spec,
	}
	coredefaults.SetObjectDefaults_Pod(&result)
	// Apply the actual built-in admission plugins against synthetic caches.
	var internalPod internal.Pod
	check(coredefaults.Convert_v1_Pod_To_core_Pod(&result, &internalPod, nil))
	client := fake.NewClientset()
	informers := informers.NewSharedInformerFactory(client, 0)
	account := &core.ServiceAccount{ObjectMeta: metav1.ObjectMeta{
		Name: result.Spec.ServiceAccountName, Namespace: namespace,
	}}
	check(informers.Core().V1().ServiceAccounts().Informer().GetStore().Add(account))
	attrs := admission.NewAttributesRecord(&internalPod, nil, core.SchemeGroupVersion.WithKind("Pod"),
		namespace, result.Name, core.SchemeGroupVersion.WithResource("pods"), "", admission.Create,
		nil, true, nil)
	sa := serviceaccount.NewServiceAccount()
	sa.SetExternalKubeClientSet(client)
	sa.SetExternalKubeInformerFactory(informers)
	sa.SetReadyFunc(func() bool { return true })
	check(sa.Admit(context.Background(), attrs, nil))
	prio := priority.NewPlugin()
	prio.SetExternalKubeClientSet(client)
	prio.SetExternalKubeInformerFactory(informers)
	check(prio.Admit(context.Background(), attrs, nil))
	check(coredefaults.Convert_core_Pod_To_v1_Pod(&internalPod, &result, nil))
	return result
}

func externalPodSpec(spec *core.PodSpec) {
	var converted internal.PodSpec
	check(coredefaults.Convert_v1_PodSpec_To_core_PodSpec(spec, &converted, nil))
	check(coredefaults.Convert_core_PodSpec_To_v1_PodSpec(&converted, spec, nil))
}
