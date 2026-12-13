package main

import (
	"bytes"
	"context"
	"fmt"
	"io"
	"os"
	"strings"

	"github.com/go-logr/logr"
	console "github.com/openshift/api/console/v1"
	"github.com/stackrox/rox/image"
	platform "github.com/stackrox/rox/operator/api/v1alpha1"
	centralTranslation "github.com/stackrox/rox/operator/internal/central/values/translation"
	"github.com/stackrox/rox/operator/internal/common/confighash"
	"github.com/stackrox/rox/operator/internal/common/labels"
	"github.com/stackrox/rox/operator/internal/common/rendercache"
	"github.com/stackrox/rox/operator/internal/overlays"
	"github.com/stackrox/rox/operator/internal/securedcluster/extensions"
	securedTranslation "github.com/stackrox/rox/operator/internal/securedcluster/values/translation"
	"github.com/stackrox/rox/pkg/helm/charts"
	"github.com/stackrox/rox/pkg/images/defaults"
	"helm.sh/helm/v3/pkg/chartutil"
	"helm.sh/helm/v3/pkg/engine"
	"helm.sh/helm/v3/pkg/kube"
	"helm.sh/helm/v3/pkg/postrender"
	core "k8s.io/api/core/v1"
	metav1 "k8s.io/apimachinery/pkg/apis/meta/v1"
	"k8s.io/apimachinery/pkg/apis/meta/v1/unstructured"
	"k8s.io/apimachinery/pkg/runtime"
	"k8s.io/apimachinery/pkg/util/yaml"
	"k8s.io/cli-runtime/pkg/resource"
	"sigs.k8s.io/controller-runtime/pkg/client"
	"sigs.k8s.io/controller-runtime/pkg/client/fake"
)

func check(err error) {
	if err != nil {
		panic(err)
	}
}

func readCR(path string) *unstructured.Unstructured {
	data, err := os.ReadFile(path)
	check(err)
	obj := &unstructured.Unstructured{}
	check(yaml.Unmarshal(data, &obj.Object))
	return obj
}

func main() {
	central := readCR(os.Args[1])
	secured := readCR(os.Args[2])
	ca, err := os.ReadFile(os.Args[3])
	check(err)
	scheme := runtime.NewScheme()
	check(core.AddToScheme(scheme))
	check(platform.AddToScheme(scheme))
	check(console.AddToScheme(scheme))
	objects := []client.Object{central.DeepCopy(), secured.DeepCopy()}
	for _, name := range []string{"sensor-tls", "admission-control-tls", "collector-tls"} {
		objects = append(objects, &core.Secret{ObjectMeta: metav1.ObjectMeta{Namespace: secured.GetNamespace(), Name: name}, Data: map[string][]byte{"ca.pem": ca}})
	}
	fc := fake.NewClientBuilder().WithScheme(scheme).WithObjects(objects...).Build()
	ctx := context.Background()
	centralValues, err := centralTranslation.New(fc).Translate(ctx, central)
	check(err)
	securedValues, err := securedTranslation.New(fc, fc).Translate(ctx, secured)
	check(err)
	cache := rendercache.NewRenderCache()
	render(central, centralValues, image.CentralServicesChartPrefix, cache)
	check(extensions.SensorCAHashExtension(fc, fc, cache)(ctx, secured, nil, logr.Discard()))
	render(secured, securedValues, image.SecuredClusterServicesChartPrefix, cache)
}

func render(cr *unstructured.Unstructured, values chartutil.Values, prefix image.ChartPrefix, cache *rendercache.RenderCache) {
	meta := charts.GetMetaValuesForFlavor(defaults.GetImageFlavorFromEnv())
	meta.Operator = true
	meta.ImagePullSecrets.AllowNone = true
	ch, err := image.GetDefaultImage().LoadChart(prefix, meta)
	check(err)
	caps := chartutil.DefaultCapabilities.Copy()
	caps.KubeVersion = chartutil.KubeVersion{Version: "v1.34.1", Major: "1", Minor: "34"}
	caps.APIVersions = chartutil.VersionSet{"v1", "apps/v1", "batch/v1", "policy/v1", "admissionregistration.k8s.io/v1"}
	vals, err := chartutil.ToRenderValues(ch, values, chartutil.ReleaseOptions{
		Name: cr.GetName(), Namespace: cr.GetNamespace(), Revision: 1, IsInstall: true,
	}, caps)
	check(err)
	rendered, err := engine.Render(ch, vals)
	check(err)
	manifests := &bytes.Buffer{}
	for name, content := range rendered {
		if !strings.HasSuffix(name, "NOTES.txt") && strings.TrimSpace(content) != "" {
			fmt.Fprintf(manifests, "---\n%s\n", content)
		}
	}
	client := offlineKube{}
	for _, renderer := range []postrender.PostRenderer{
		overlays.NewOverlayPostRenderer(cr, cr.GetNamespace()),
		labels.NewLabelPostRenderer(client, labels.DefaultLabels()),
		confighash.NewPodTemplateAnnotationPostRenderer(client, cr, cache),
	} {
		manifests, err = renderer.Run(manifests)
		check(err)
	}
	resources, err := client.Build(manifests, false)
	check(err)
	for _, info := range resources {
		obj := info.Object.(*unstructured.Unstructured)
		if obj.GetKind() == "Deployment" || obj.GetKind() == "DaemonSet" || (obj.GetKind() == "ServiceAccount" && obj.GetName() == "collector") {
			data, err := obj.MarshalJSON()
			check(err)
			fmt.Println(string(data))
		}
	}
}

// The pinned post-renderers only use Build. Decode their resource streams
// here so they can operate without a discovery client or API connection.
type offlineKube struct{ kube.Interface }

func (offlineKube) Build(input io.Reader, _ bool) (kube.ResourceList, error) {
	decoder := yaml.NewYAMLOrJSONDecoder(input, 4096)
	var resources kube.ResourceList
	for {
		obj := &unstructured.Unstructured{}
		if err := decoder.Decode(obj); err == io.EOF {
			return resources, nil
		} else if err != nil {
			return nil, err
		}
		if obj.GetKind() != "" {
			resources = append(resources, &resource.Info{Object: obj, Namespace: obj.GetNamespace(), Name: obj.GetName()})
		}
	}
}
