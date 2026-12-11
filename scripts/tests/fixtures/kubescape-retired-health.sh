# Test-only snapshot of pre-retirement pod-report functions (33bf0360).
# Never included in a deployed Kustomization.
assessment_health() {
  assessment_rows="$(kubectl --request-timeout=15s get configmap kubescape-assessment-status -n kubescape -o go-template='{{index .data "vulnerability.lastSuccessfulAssessmentAt"}}|{{index .data "posture.lastSuccessfulAssessmentAt"}}|{{index .data "vulnerability.state"}}|{{index .data "posture.state"}}|{{index .data "database.built"}}|{{index .data "coverage.state"}}|{{index .data "coverage.validUntil"}}|{{index .data "coverage.expected"}}|{{index .data "coverage.healthy"}}|{{index .data "posture.scopeCount"}}|{{index .data "coverage.observedAt"}}')" || assessment_rows="||||||||||"
  IFS='|' read -r vulnerability_time posture_time vulnerability_state posture_state database_built coverage_state coverage_until coverage_expected coverage_healthy posture_scope coverage_observed <<EOF
$assessment_rows
EOF
  assessment_now="$(date -u +%s)"
  mode_health() {
    # Accept only timestamps, never copy arbitrary ConfigMap text.
    evidence_epoch=""
    case "$2" in
      ????-??-??T*Z) evidence_epoch="$(date -u -d "$2" +%s 2>/dev/null)" || evidence_epoch="" ;;
    esac
    evidence_age=null
    mode_state=unknown
    if [ -n "$evidence_epoch" ]; then
      evidence_age=$((assessment_now - evidence_epoch))
      if [ "$evidence_age" -ge 0 ]; then
        mode_state=stale
        [ "$evidence_age" -gt "$3" ] || mode_state=healthy
      else
        evidence_age=null
      fi
    fi
    case "$4" in healthy|stale|failed|unknown) attempt_state="$4" ;; *) attempt_state=unknown ;; esac
    if [ "$1" != database ]; then
      # Preserve evidence age, but never mask the latest failure
      # or interrupted/unknown attempt with a cached success.
      case "$attempt_state" in
        failed|unknown) mode_state="$attempt_state" ;;
        stale) [ "$mode_state" = unknown ] || mode_state=stale ;;
      esac
    fi
    printf '"%s":{"state":"%s","evidenceAgeSeconds":%s,"maximumAgeSeconds":%s,"lastAttemptState":"%s"}' "$1" "$mode_state" "$evidence_age" "$3" "$attempt_state"
  }
  vulnerability_health="$(mode_health vulnerability "$vulnerability_time" 259200 "$vulnerability_state")"
  [ "$posture_scope" = 49 ] || posture_state=unknown
  posture_health="$(mode_health posture "$posture_time" 93600 "$posture_state")"
  database_health="$(mode_health database "$database_built" 1209600 unknown)"
  database_epoch="$(date -u -d "$database_built" +%s 2>/dev/null)" || database_epoch=""
  database_freshness=unknown
  if [ -n "$database_epoch" ]; then
    database_age=$((assessment_now - database_epoch))
    if [ "$database_age" -ge 0 ]; then
      database_freshness=expired
      [ "$database_age" -gt 1209600 ] || database_freshness=grace
      [ "$database_age" -gt 604800 ] || database_freshness=fresh
    fi
  fi
  # Report only bounded aggregate counts, never private inventory rows.
  cohort_state=unknown
  cohort_expected=null
  cohort_healthy=null
  case "$coverage_expected:$coverage_healthy" in
    [1-9]:[0-9]|1[0-2]:[0-9]|1[0-2]:1[0-2])
      if [ "$coverage_healthy" -le "$coverage_expected" ]; then
        cohort_expected="$coverage_expected"
        cohort_healthy="$coverage_healthy"
        if [ "$coverage_state" = healthy ] && [ "$coverage_expected" = 12 ] && [ "$coverage_healthy" = "$coverage_expected" ]; then
          case "$coverage_until" in
            ????-??-??T*Z)
              cohort_expiry="$(date -u -d "$coverage_until" +%s 2>/dev/null)" || cohort_expiry=""
              if [ -n "$cohort_expiry" ]; then
                cohort_state=stale
                [ "$cohort_expiry" -lt "$assessment_now" ] || cohort_state=healthy
              fi ;;
          esac
        fi
      fi ;;
  esac
  # A recent inventory observation is required independently of the scan age.
  observed_epoch=""
  case "$coverage_observed" in
    ????-??-??T??:??:??Z|????-??-??T??:??:??.??????Z) observed_epoch="$(date -u -d "$coverage_observed" +%s 2>/dev/null)" || observed_epoch="" ;;
  esac
  if [ -z "$observed_epoch" ] || [ "$observed_epoch" -gt "$assessment_now" ]; then
    cohort_state=unknown
  elif [ "$((assessment_now - observed_epoch))" -gt 3900 ]; then
    cohort_state=stale
  fi
  assessment_state="$cohort_state"
  case "$vulnerability_health$posture_health$database_health" in *'"state":"stale"'*) assessment_state=stale ;; esac
  case "$vulnerability_health$posture_health$database_health" in *'"state":"unknown"'*) assessment_state=unknown ;; esac
  case "$vulnerability_health$posture_health$database_health" in *'"state":"failed"'*) assessment_state=failed ;; esac
  printf '{"status":"%s","observedAt":"%s","databaseFreshness":"%s",%s,%s,%s,"coverage":{"state":"%s","expected":%s,"healthy":%s}}\n' "$assessment_state" "$(date -u +%Y-%m-%dT%H:%M:%SZ)" "$database_freshness" "$vulnerability_health" "$posture_health" "$database_health" "$cohort_state" "$cohort_expected" "$cohort_healthy" > /work/kubescape-health.json.tmp
  mv /work/kubescape-health.json.tmp /work/kubescape-health.json
}

reporter_health() {
  # Existing list-only Job RBAC; select the exact CronJob controller owner.
  # Latest attempt wins, even if an older successful Job is retained.
  rows="$(kubectl --request-timeout=15s get jobs -n "$1" -o jsonpath='{range .items[*]}{.metadata.creationTimestamp}{"|"}{range .metadata.ownerReferences[?(@.controller==true)]}{.kind}{"/"}{.name}{end}{"|"}{range .status.conditions[?(@.type=="Complete")]}{.status}{end}{"|"}{range .status.conditions[?(@.type=="Failed")]}{.status}{end}{"|"}{.status.completionTime}{"\n"}{end}' 2>/dev/null)" || { printf unknown; return; }
  latest="$(printf '%s\n' "$rows" | awk -F '|' -v owner="CronJob/$2" '$2 == owner' | sort -r | head -n 1)"
  [ -n "$latest" ] || { printf unknown; return; }
  IFS='|' read -r created owner complete failed finished <<EOF
$latest
EOF
  case "$created" in ????-??-??T*Z) ;; *) printf unknown; return ;; esac
  started="$(date -u -d "$created" +%s 2>/dev/null)" || { printf unknown; return; }
  current="$(date -u +%s)"
  [ "$started" -le "$current" ] || { printf unknown; return; }
  [ "$failed" != True ] || { printf failed; return; }
  [ "$complete" = True ] || { printf unknown; return; }
  case "$finished" in ????-??-??T*Z) ;; *) printf unknown; return ;; esac
  ended="$(date -u -d "$finished" +%s 2>/dev/null)" || { printf unknown; return; }
  [ "$ended" -ge "$started" ] && [ "$ended" -le "$current" ] || { printf unknown; return; }
  [ "$((current - started))" -le "$3" ] || { printf stale; return; }
  printf healthy
}

kyverno_controllers_health() {
  rows="$(kubectl --request-timeout=15s get deployments -n kyverno -o jsonpath='{range .items[*]}{.metadata.name}{"|"}{.metadata.generation}{"|"}{.status.observedGeneration}{"|"}{.spec.replicas}{"|"}{.status.availableReplicas}{"\n"}{end}' 2>/dev/null)" || { printf unknown; return; }
  printf '%s\n' "$rows" | awk -F '|' '
    BEGIN { required["kyverno-admission-controller"]=2; required["kyverno-background-controller"]=1;
            required["kyverno-reports-controller"]=1; required["kyverno-cleanup-controller"]=1 }
    $1 in required {
      seen[$1]++
      if (NF != 5 || $2 !~ /^[0-9]+$/ || $3 !~ /^[0-9]+$/ || $4 !~ /^[0-9]+$/) unknown=1
      else if ($2 != $3 || $4+0 < required[$1] || $5+0 != $4+0) failed=1
    }
    END { for (name in required) if (seen[name] != 1) unknown=1;
          print (failed ? "failed" : unknown ? "unknown" : "healthy") }
  '
}

publisher_stages_health() {
  # Use the exact latest CronJob-owned Job and its controller UID.
  # A missing, active, ambiguous or old result cannot assert success.
  unknown_stages() { printf 'unknown|unknown|unknown'; }
  rows="$(kubectl --request-timeout=15s get jobs -n monitoring -o jsonpath='{range .items[*]}{.metadata.creationTimestamp}{"|"}{.metadata.name}{"|"}{.metadata.uid}{"|"}{range .metadata.ownerReferences[?(@.controller==true)]}{.kind}{"/"}{.name}{end}{"|"}{range .status.conditions[?(@.type=="Complete")]}{.status}{end}{"|"}{range .status.conditions[?(@.type=="Failed")]}{.status}{end}{"\n"}{end}' 2>/dev/null)" || { unknown_stages; return; }
  latest="$(printf '%s\n' "$rows" | awk -F '|' '$4 == "CronJob/security-incident-publisher"' | sort -r | head -n 1)"
  [ -n "$latest" ] || { unknown_stages; return; }
  IFS='|' read -r created job uid owner complete failed <<EOF
$latest
EOF
  case "$job" in security-incident-publisher-*) ;; *) unknown_stages; return ;; esac
  [ -n "$uid" ] || { unknown_stages; return; }
  started="$(date -u -d "$created" +%s 2>/dev/null)" || { unknown_stages; return; }
  current="$(date -u +%s)"
  [ "$started" -le "$current" ] || { unknown_stages; return; }
  [ "$((current - started))" -le 1200 ] || { printf 'stale|stale|stale'; return; }
  if [ "$complete" != True ] && [ "$failed" != True ]; then unknown_stages; return; fi
  pods="$(kubectl --request-timeout=15s get pods -n monitoring -l app.kubernetes.io/name=security-incident-publisher -o jsonpath='{range .items[*]}{range .metadata.ownerReferences[?(@.controller==true)]}{.kind}{"/"}{.name}{"|"}{.uid}{end}{"|"}{range .status.containerStatuses[?(@.name=="publisher")]}{.state.terminated.exitCode}{"|"}{.state.terminated.message}{end}{"\n"}{end}' 2>/dev/null)" || { unknown_stages; return; }
  # Only emit an exact code-owned enum combination, not the message.
  message="$(printf '%s\n' "$pods" | awk -F '|' -v job="Job/$job" -v uid="$uid" '$1==job && $2==uid {n++; if($3~/^[01]$/ && $5~/^(healthy|failed|unknown)$/ && $6~/^(healthy|failed|unknown)$/) {if(NF==7 && $4=="security-v2" && $7~/^(healthy|failed|unknown)$/) {value=$5 "|" $6 "|" $7; code=$3} else if(NF==6 && $4=="security-v1") {value=$5 "|" $6 "|unknown"; code=$3}}} END {if(n==1 && value!="") print code "|" value}')"
  case "$message:$complete:$failed" in
    '0|healthy|healthy|healthy:True:') printf 'healthy|healthy|healthy' ;;
    '0|healthy|healthy|unknown:True:') printf 'healthy|healthy|unknown' ;;
    1\|*::True)
      case "$message" in
        '1|healthy|healthy|healthy'|'1|healthy|healthy|unknown') unknown_stages ;;
        *) printf '%s' "${message#*|}" ;;
      esac ;;
    *) unknown_stages ;;
  esac
}

security_reporting_health() {
  stages="$(publisher_stages_health)"
  native_state="${stages%%|*}"
  remaining="${stages#*|}"
  cve_state="${remaining%%|*}"
  capacity_state="${remaining#*|}"
  policy_state="$(reporter_health monitoring security-policy-publisher 5400)"
  controllers_state="$(kyverno_controllers_health)"
  assurance_state="$(reporter_health kyverno kyverno-policy-assurance 5400)"
  reporting_state=healthy
  for state in "$native_state" "$policy_state" "$controllers_state"; do
    [ "$state" = healthy ] || reporting_state=unhealthy
  done
  printf '{"status":"%s","observedAt":"%s","nativePublisher":"%s","cvePublisher":"%s","receiverCapacity":"%s","kyvernoPublisher":"%s","kyvernoControllers":"%s","kyvernoAssurance":"%s"}\n' "$reporting_state" "$(date -u +%Y-%m-%dT%H:%M:%SZ)" "$native_state" "$cve_state" "$capacity_state" "$policy_state" "$controllers_state" "$assurance_state" > /work/security-reporting-health.json.tmp
  mv /work/security-reporting-health.json.tmp /work/security-reporting-health.json
}

