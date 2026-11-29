#!/usr/bin/env python3
"""Generate an additive native Zabbix 8.0 infrastructure template; no API writes.

Uses the existing TLS KSM endpoint, supported custom-resource state and native
Prometheus/LLD/trigger functions. Import manually after reviewed GitOps rollout.
"""
import argparse
from pathlib import Path
import uuid

from build_kubernetes_profile import serialize

NAME = 'Homelab Infrastructure state by HTTP'
MASTER = 'infra.state.metrics'
FLUX_KINDS = ['Kustomization','HelmRelease','GitRepository','OCIRepository','HelmRepository']
SOURCE_PROBLEM = 'Infrastructure: State telemetry unavailable or incomplete'
BACKUP_JOBS = [('longhorn-system','longhorn-latest-backup-retention'),
               ('longhorn-system','default-weekly-system-backup'),
               ('gitea','gitea-cold-backup'),('immich','restic-immich-photos')]

# KSM 2.18 groups all nine CR informers under *unstructured.Unstructured.
# Successful LIST/WATCH counters exist even for empty collections; error series
# are lazy and may legitimately be absent. Parse with Zabbix before qualifying.
QUALIFY_TELEMETRY = r'''
var rows = JSON.parse(value), totals = {}, seen = {}, started;
for (var i = 0; i < rows.length; i++) {
    var row = rows[i], n = Number(row.value);
    if (row.name === 'process_start_time_seconds') {
        if (!isFinite(n) || n <= 0 || started !== undefined) throw 'Invalid process start';
        started = n;
    }
    var method = row.name === 'kube_state_metrics_list_total' ? 'list' :
                 row.name === 'kube_state_metrics_watch_total' ? 'watch' : '';
    if (!method) continue;
    var labels = row.labels || {}, resource = labels.resource, result = labels.result;
    if (!resource || (result !== 'success' && result !== 'error') ||
        !isFinite(n) || n < 0 || Math.floor(n) !== n) throw 'Invalid informer counter';
    var key = method + '/' + resource + '/' + result;
    if (seen[key] !== undefined) throw 'Duplicate informer counter';
    seen[key] = n;
    totals[method] = (totals[method] || 0) + (result === 'error' ? n : 0);
}
var required = {'*v1.Node': 1, '*v1.CronJob': 1, '*unstructured.Unstructured': 9};
for (var method in {list: 1, watch: 1}) {
    for (var resource in required) {
        var n = seen[method + '/' + resource + '/success'];
        if (n === undefined || n < required[resource]) throw 'Missing successful informer coverage';
    }
}
if (started === undefined) throw 'Missing process start';
return JSON.stringify({list: totals.list, watch: totals.watch, started: started});
'''.strip()


def uid(name):
    return uuid.UUID(bytes=uuid.uuid5(uuid.NAMESPACE_URL, 'homelab-infra-2343:' + name).bytes, version=4).hex


def path(key):
    return '/' + NAME + '/' + key


def fresh(key):
    return (f'count({path(key)},3m)>=3 and nodata({path(key)},90s)=0 and nodata({path(MASTER)},90s)=0 '
            f'and nodata({path("infra.ksm.telemetry")},90s)=0 '
            f'and nodata({path("infra.ksm.started")},90s)=0 and changecount({path("infra.ksm.started")},3m)=0 and '
            + ' and '.join(f'count({path("infra.ksm."+method+".errors")},3m)>=3 '
                           f'and nodata({path("infra.ksm."+method+".errors")},90s)=0 '
                           f'and min({path("infra.ksm."+method+".errors")},3m)>=0 '
                           f'and max({path("infra.ksm."+method+".errors")},3m)=0 '
                           f'and monoinc({path("infra.ksm."+method+".counter")},3m)=1'
                           for method in ('list','watch')))


def dependency(name, expression):
    return {'name': name, 'expression': expression}


SOURCE_EXPR = (f'nodata({path(MASTER)},5m)=1 or nodata({path("infra.ksm.telemetry")},5m)=1 or '
               f'nodata({path("infra.backup.target")},5m)=1 or '
               f'nodata({path("infra.ksm.started")},5m)=1 or changecount({path("infra.ksm.started")},3m)>0 or '
               + ' or '.join(f'nodata({path("infra.ksm."+method+".errors")},5m)=1 '
                             f'or min({path("infra.ksm."+method+".errors")},5m)<0 '
                             f'or max({path("infra.ksm."+method+".errors")},5m)>0 '
                             f'or monoinc({path("infra.ksm."+method+".counter")},3m)=0'
                             for method in ('list','watch')))
SOURCE_DEP = dependency(SOURCE_PROBLEM, SOURCE_EXPR)


def trigger(name, bad, good, key, priority='AVERAGE', dependencies=None, description=''):
    return {'uuid': uid(name), 'name': name, 'expression': bad,
            'recovery_mode': 'RECOVERY_EXPRESSION',
            'recovery_expression': good + ' and ' + fresh(key), 'priority': priority,
            'description': description + ' Recovery requires recent samples, fresh valid zero error rates and a restart/reset-free telemetry window. Recent samples can predate the problem. No remediation is executed.',
            'dependencies': [dict(SOURCE_DEP), *(dependencies or [])],
            'tags': [{'tag': 'scope', 'value': 'availability'}]}


def item(key, pattern, *, default=None, units=None):
    step = {'type': 'PROMETHEUS_PATTERN', 'parameters': [pattern, 'value', '']}
    if default is not None:
        step.update(error_handler='CUSTOM_VALUE', error_handler_params=str(default))
    d = {'uuid': uid(key), 'name': key, 'type': 'DEPENDENT', 'key': key,
         'history': '7d', 'trends': '90d', 'value_type': 'FLOAT',
         'master_item': {'key': MASTER}, 'preprocessing': [step],
         'tags': [{'tag': 'component', 'value': 'infrastructure'}]}
    if units:
        d['units'] = units
    return d


def aggregate(key, pattern, function, default=None):
    d = item(key, pattern, default=default)
    d['preprocessing'][0]['parameters'] = [pattern, 'function', function]
    if default is not None:
        # A genuinely empty collection is zero, not an arbitrary parser failure.
        # KSM omits HELP/TYPE as well as samples for an empty CR collection.
        # Source confidence comes from qualified LIST/WATCH telemetry; missing
        # archive series must reach the backup problem without freezing Flux.
        d['preprocessing'] = [
            {'type':'PROMETHEUS_TO_JSON','parameters':[pattern]},
            {'type':'JAVASCRIPT','parameters':[
                'var rows=JSON.parse(value), result='+str(default)+'; '
                'for(var i=0;i<rows.length;i++){var n=Number(rows[i].value); '
                'if(!isFinite(n)||n<0)throw "Invalid collection value"; result=Math.max(result,n);} return result;']}]
    return d


def discovery(key, metric, prototypes, triggers, labels=None):
    return {'uuid': uid(key), 'name': key, 'type': 'DEPENDENT', 'key': key,
            'master_item': {'key': MASTER}, 'lifetime': '30d',
            'enabled_lifetime_type': 'DISABLE_AFTER', 'enabled_lifetime': '1h',
            'preprocessing': [{'type': 'PROMETHEUS_TO_JSON', 'parameters': [metric]}],
            'lld_macro_paths': [{'lld_macro': '{#' + k + '}', 'path': '$.labels.' + v}
                                for k,v in (labels or {'NAMESPACE':'namespace','NAME':'name','KIND':'customresource_kind'}).items()],
            'item_prototypes': prototypes, 'trigger_prototypes': triggers}


def build():
    master = {'uuid': uid(MASTER), 'name': 'Infrastructure state: raw KSM telemetry',
              'type': 'HTTP_AGENT', 'key': MASTER, 'value_type': 'TEXT',
              'delay': '1m', 'history': '1h', 'trends': '0',
              'url': '{$INFRA.STATE.URL}', 'status_codes': '200',
              'verify_peer': 'YES', 'verify_host': 'YES', 'follow_redirects': 'NO', 'timeout': '10s',
              'preprocessing': [{'type':'MATCHES_REGEX','parameters':[r'(?m)^kube_node_info\{[^\r\n]+\} 1(?:\.0+)?$']}],
              'description': 'Every poll is retained. Non-200/TLS/missing node inventory stop updates. Empty resource collections are valid; family/field coverage is checked by dependent items. '
                             'Fresh HTTP samples do not prove a current informer cache; validate list/watch health separately.',
              'triggers': [{'uuid':uid(SOURCE_PROBLEM),'name':SOURCE_PROBLEM,'expression':SOURCE_EXPR,
                            'recovery_mode':'RECOVERY_EXPRESSION','recovery_expression':fresh(MASTER),
                            'priority':'WARNING','tags':[{'tag':'scope','value':'availability'}]}]}
    items=[master]
    telemetry = dict(master, uuid=uid('infra.ksm.telemetry'), key='infra.ksm.telemetry',
                     name='KSM: informer telemetry', url='{$INFRA.TELEMETRY.URL}',
                     preprocessing=[{'type':'MATCHES_REGEX','parameters':[r'(?m)^kube_state_metrics_build_info\{[^\r\n]+\} 1$']},
                                    {'type':'PROMETHEUS_TO_JSON','parameters':['']},
                                    {'type':'JAVASCRIPT','parameters':[QUALIFY_TELEMETRY]}],
                     description='Native parsed counters qualified for Node, CronJob and nine aggregated CR informers. Missing/malformed counters fail collection; absent error series are zero only with successful coverage. Process start/reset gates confidence, not silent-cache freshness.')
    telemetry.pop('triggers')
    items.append(telemetry)
    for method in ('list','watch'):
        for suffix,rate in [('counter',False),('errors',True)]:
            counter=item('infra.ksm.'+method+'.'+suffix,'')
            counter['master_item']['key']='infra.ksm.telemetry'
            counter['preprocessing']=[{'type':'JSONPATH','parameters':['$.'+method]}]
            if rate:counter['preprocessing'].append({'type':'CHANGE_PER_SECOND'})
            counter['description']='Qualified error counter'+(' rate; negative reset deltas are discarded by native preprocessing.' if rate else '; decreases invalidate the recovery window.')
            items.append(counter)
    started=item('infra.ksm.started','')
    started['master_item']['key']='infra.ksm.telemetry'
    started['preprocessing']=[{'type':'JSONPATH','parameters':['$.started']}]
    items.append(started)
    rules=[]
    # Flux: stable kind/namespace/name identity, no revisions or URLs in labels.
    for kind in FLUX_KINDS:
        suffix='["'+kind+'/{#NAMESPACE}/{#NAME}"]'
        sel='{customresource_kind="{#KIND}",namespace="{#NAMESPACE}",name="{#NAME}"}'
        keys={k:'infra.flux.'+k+suffix for k in ['ready','generation','observed_generation','suspended']}
        proto=[item(keys[k],'homelab_flux_'+kind.lower()+'_'+k+sel) for k in keys]
        suspended=trigger('Flux '+kind+' {#NAMESPACE}/{#NAME}: Suspended for one hour',
            f'min({path(keys["suspended"])},1h)=1 and count({path(keys["suspended"])},1h)>=60',
            f'max({path(keys["suspended"])},3m)=0',keys['suspended'],'WARNING',
            description='Resume only after checking maintenance intent; use native maintenance for planned work.')
        problem=trigger('Flux '+kind+' {#NAMESPACE}/{#NAME}: Not Ready or generation not reconciled',
            f'((max({path(keys["ready"])},5m)=0 and count({path(keys["ready"])},5m)>=5) or '
            f'(min({path(keys["generation"])},5m)>max({path(keys["observed_generation"])},5m) and count({path(keys["observed_generation"])},5m)>=5)) '
            f'and last({path(keys["suspended"])})=0',
            f'min({path(keys["ready"])},3m)=1 and last({path(keys["generation"])})=last({path(keys["observed_generation"])}) '
            f'and max({path(keys["suspended"])},3m)=0',keys['ready'],
            description='Inspect this object conditions and its source/dependency chain. Kubernetes Ready=True must match observedGeneration.')
        missing=trigger('Flux '+kind+' {#NAMESPACE}/{#NAME}: State fields missing',
            ' or '.join(f'nodata({path(k)},5m)=1' for k in keys.values()),
            ' and '.join(f'nodata({path(k)},90s)=0' for k in keys.values()),keys['ready'],'WARNING')
        rules.append(discovery('infra.flux.discovery['+kind+']','homelab_flux_'+kind.lower()+'_info',proto,[suspended,problem,missing]))
    # Longhorn volumes: a detached retained recovery clone is not a faulted volume.
    suffix='["{#NAME}"]'; sel='{namespace="{#NAMESPACE}",name="{#NAME}"'
    keys={k:'infra.volume.'+k+suffix for k in ['healthy','degraded','faulted','attached','last_backup','replicas']}
    proto=[item(keys[k],'homelab_longhorn_volume_robustness'+sel+',state="'+k+'"}') for k in ['healthy','degraded','faulted']]
    proto += [item(keys['attached'],'homelab_longhorn_volume_state'+sel+',state="attached"}'),
              item(keys['last_backup'],'homelab_longhorn_volume_last_backup'+sel+'}',default=0,units='unixtime'),
              item(keys['replicas'],'homelab_longhorn_volume_replicas'+sel+'}')]
    fault=trigger('Longhorn {#NAME}: Faulted',f'last({path(keys["faulted"])})=1',
                  f'max({path(keys["faulted"])},3m)=0',keys['faulted'],'HIGH',
                  description='Data availability at risk. Inspect replicas/engine and protect backups; no automated repair.')
    health=trigger('Longhorn {#NAME}: Degraded or attached without healthy robustness',
        f'(min({path(keys["degraded"])},5m)=1 or (min({path(keys["attached"])},5m)=1 and max({path(keys["healthy"])},5m)=0)) '
        f'and count({path(keys["healthy"])},5m)>=5',
        f'max({path(keys["degraded"])},3m)=0 and (max({path(keys["attached"])},3m)=0 or min({path(keys["healthy"])},3m)=1)',
        keys['healthy'],dependencies=[dependency(fault['name'],fault['expression'])],
        description='Inspect replica placement/rebuild state. Robustness does not prove three distinct running RW replicas.')
    backup=trigger('Longhorn {#NAME}: Backup absent, future dated or older than eight days',
        f'last({path(keys["last_backup"])})=0 or now()-last({path(keys["last_backup"])})>{{$INFRA.BACKUP.MAX.AGE}} or last({path(keys["last_backup"])})>now()+300',
        f'min({path(keys["last_backup"])},3m)>0 and now()-min({path(keys["last_backup"])},3m)<{{$INFRA.BACKUP.MAX.AGE}} '
        f'and max({path(keys["last_backup"])},3m)<=now()+300',keys['last_backup'],
        description='Weekly cadence plus one day grace. Timestamp is Longhorn lastBackupAt, not source snapshot age, application consistency or restore proof.')
    replica=trigger('Longhorn {#NAME}: Fewer than three configured replicas',f'last({path(keys["replicas"])})<3',
                    f'min({path(keys["replicas"])},3m)>=3',keys['replicas'],'WARNING')
    missing=trigger('Longhorn {#NAME}: Volume health fields missing',
        ' or '.join(f'nodata({path(keys[k])},5m)=1' for k in ['healthy','attached','faulted','replicas']),
        ' and '.join(f'nodata({path(keys[k])},90s)=0' for k in ['healthy','attached','faulted','replicas']),keys['healthy'],'WARNING')
    rules.append(discovery('infra.volume.discovery','homelab_longhorn_volume_info',proto,[fault,health,backup,replica,missing]))
    # Existing core KSM CronJob status survives Job TTL; a failed run is not
    # erased by disappearance of a Job/Pod. Last successful completion controls recovery.
    metric='kube_cronjob_info{namespace=~"longhorn-system|gitea|immich",cronjob=~"longhorn-latest-backup-retention|default-weekly-system-backup|gitea-cold-backup|restic-immich-photos"}'
    sel='{namespace="{#NAMESPACE}",cronjob="{#NAME}"}'; suffix='["{#NAMESPACE}/{#NAME}"]'
    keys={k:'infra.backup.job.'+k+suffix for k in ['scheduled','success','suspended']}
    proto=[item(keys['scheduled'],'kube_cronjob_status_last_schedule_time'+sel,default=0),
           item(keys['success'],'kube_cronjob_status_last_successful_time'+sel,default=0),
           item(keys['suspended'],'kube_cronjob_spec_suspend'+sel)]
    # Per-CronJob context macros qualify daily/weekly/fortnightly policies.
    age='{$INFRA.JOB.MAX.AGE:"{#NAMESPACE}/{#NAME}"}'
    job=trigger('Backup job {#NAMESPACE}/{#NAME}: No successful completion within policy',
        f'last({path(keys["success"])})=0 or now()-last({path(keys["success"])})>{age} or '
        f'(last({path(keys["scheduled"])})>last({path(keys["success"])}) and now()-last({path(keys["scheduled"])})>86400) or last({path(keys["suspended"])})=1',
        f'min({path(keys["success"])},3m)>0 and now()-min({path(keys["success"])},3m)<{age} '
        f'and last({path(keys["success"])})>=last({path(keys["scheduled"])}) and max({path(keys["suspended"])},3m)=0',
        keys['success'],'WARNING',description='One day grace for an unfinished attempt; age limit also catches missed scheduling. Retention success is cleanup evidence, not backup/restore evidence. Do not rerun destructive cleanup automatically.')
    rules.append(discovery('infra.backup.job.discovery',metric,proto,[job],{'NAMESPACE':'namespace','NAME':'cronjob'}))
    # Fixed items exist at first import and outlive LLD loss/disable/expiry.
    for namespace,name in BACKUP_JOBS:
        key='infra.backup.job.present["'+namespace+'/'+name+'"]'
        present=item(key,'')
        present['preprocessing']=[
            {'type':'PROMETHEUS_TO_JSON','parameters':['kube_cronjob_info{namespace="'+namespace+'",cronjob="'+name+'"}']},
            {'type':'JAVASCRIPT','parameters':['var rows=JSON.parse(value); if(rows.length>1 || (rows.length===1 && Number(rows[0].value)!==1)) throw "Invalid CronJob presence"; return rows.length;']}]
        present['triggers']=[trigger('Backup job '+namespace+'/'+name+': Expected CronJob missing',
            f'last({path(key)})=0 or nodata({path(key)},5m)=1',f'min({path(key)},3m)=1',key,'WARNING')]
        items.append(present)
    # Aggregate backup target/archive state: historical errors must not keep a
    # new successful archive in problem. max(created) selects newest attempt.
    target=item('infra.backup.target','homelab_longhorn_target_available{name="default"}')
    target['triggers']=[trigger('Longhorn: Backup target unavailable',f'last({path(target["key"])})=0',
                               f'min({path(target["key"])},3m)=1',target['key'],'HIGH')]
    items.append(target)
    for key,pattern in [('infra.backup.archive.latest','homelab_longhorn_archive_created'),
                        ('infra.backup.archive.ready','homelab_longhorn_archive_created{state="Ready",policy="always"}')]:
        items.append(aggregate(key,pattern,'max',default=0))
    archive=items[-1];k=archive['key'];latest=path('infra.backup.archive.latest')
    archive['triggers']=[trigger('Longhorn: Weekly data and configuration archive missing or incomplete',
        f'nodata({path(k)},5m)=1 or last({path(k)})=0 or now()-last({path(k)})>{{$INFRA.BACKUP.MAX.AGE}} or '
        f'(last({latest})>last({path(k)}) and now()-last({latest})>86400) or last({path(k)})>now()+300',
        f'min({path(k)},3m)>0 and now()-min({path(k)},3m)<{{$INFRA.BACKUP.MAX.AGE}} and '
        f'last({path(k)})=last({latest}) and max({path(k)},3m)<=now()+300',k,'AVERAGE',
        dependencies=[dependency(target['triggers'][0]['name'],target['triggers'][0]['expression'])],
        description='Only Ready archives with volumeBackupPolicy=always qualify. Creation time is not restore verification.')]
    # Node and physical disk capacity, rather than PVC free space.
    node=item('infra.storage.node.ready["{#NAME}"]','homelab_longhorn_node_ready{name="{#NAME}"}')
    nt=trigger('Longhorn node {#NAME}: Not Ready',f'last({path(node["key"])})=0',f'min({path(node["key"])},3m)=1',node['key'])
    nm=trigger('Longhorn node {#NAME}: Ready field missing',f'nodata({path(node["key"])},5m)=1',
               f'nodata({path(node["key"])},90s)=0',node['key'],'WARNING')
    rules.append(discovery('infra.storage.node.discovery','homelab_longhorn_node_info',[node],[nt,nm]))
    disk_keys={k:'infra.storage.disk.'+k+'["{#NAME}/{#DISK}"]' for k in ['available','capacity']}
    dp=[item(disk_keys[k],'homelab_longhorn_node_disk_'+k+'{name="{#NAME}",disk="{#DISK}"}',units='B') for k in disk_keys]
    dt=trigger('Longhorn node {#NAME} disk {#DISK}: Below physical free-space policy',
        f'last({path(disk_keys["capacity"])})>0 and last({path(disk_keys["available"])})/last({path(disk_keys["capacity"])})<{{$INFRA.DISK.FREE.MIN}}',
        f'min({path(disk_keys["available"])},3m)/last({path(disk_keys["capacity"])})>{{$INFRA.DISK.FREE.RECOVER}}',disk_keys['available'],'WARNING',
        description='25/30 percent hysteresis follows the observed 25 percent Longhorn scheduling floor; does not account for reserved capacity or prove rebuild headroom. Inspect disk scheduling and replica needs before maintenance.')
    dm=trigger('Longhorn node {#NAME} disk {#DISK}: Capacity fields missing or invalid',
        f'last({path(disk_keys["capacity"])})<=0 or nodata({path(disk_keys["capacity"])},5m)=1 or nodata({path(disk_keys["available"])},5m)=1',
        f'last({path(disk_keys["capacity"])})>0 and nodata({path(disk_keys["available"])},90s)=0',disk_keys['capacity'],'WARNING')
    rules.append(discovery('infra.storage.disk.discovery','homelab_longhorn_node_disk_capacity',dp,[dt,dm],{'NAME':'name','DISK':'disk'}))
    macros=[{'macro':'{$INFRA.STATE.URL}','value':'https://zabbix-kube-state-metrics.zabbix.svc:8080/metrics'},
            {'macro':'{$INFRA.TELEMETRY.URL}','value':'https://zabbix-kube-state-metrics.zabbix.svc:8081/metrics'},
            {'macro':'{$INFRA.BACKUP.MAX.AGE}','value':'691200'},
            {'macro':'{$INFRA.DISK.FREE.MIN}','value':'0.25'},
            {'macro':'{$INFRA.DISK.FREE.RECOVER}','value':'0.30'},
            {'macro':'{$INFRA.JOB.MAX.AGE}','value':'691200'},
            {'macro':'{$INFRA.JOB.MAX.AGE:"gitea/gitea-cold-backup"}','value':'172800'},
            {'macro':'{$INFRA.JOB.MAX.AGE:"immich/restic-immich-photos"}','value':'1468800'}]
    # Native export puts multi-item triggers at export scope. Keeping them
    # nested under one item prevents dependency resolution during import.
    triggers=[]
    for numeric in items:
        triggers.extend(numeric.pop('triggers', []))
    all_triggers=triggers+[t for rule in rules for t in rule['trigger_prototypes']]
    parents={(t['name'],t['expression']):t for t in all_triggers}
    for child in all_triggers:
        for parent in child.get('dependencies',[]):
            # Native import identifies a dependency by both problem and recovery
            # expressions when the parent uses explicit recovery.
            parent['recovery_expression']=parents[(parent['name'],parent['expression'])]['recovery_expression']
    return {'zabbix_export':{'version':'8.0','template_groups':[{'uuid':uid('group'),'name':'Templates/Homelab'}],
        'triggers':triggers,
        'templates':[{'uuid':uid(NAME),'template':NAME,'name':NAME,
            'description':'Additive native infrastructure state. KSM cache freshness, application consistency and restores require separate evidence; no incident bridge or automated repair.',
            'groups':[{'name':'Templates/Homelab'}], 'items':items,'discovery_rules':rules,'macros':macros}]}}


def main():
    parser=argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--output',type=Path,required=True)
    args=parser.parse_args()
    args.output.write_text(serialize(build()))


if __name__=='__main__':
    main()
