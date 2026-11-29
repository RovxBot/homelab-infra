#!/usr/bin/env python3
"""Disposable pinned KSM + native Zabbix qualification, Docker, internal network.

Host: python3 scripts/tests/fixtures/zabbix/qualify_infrastructure.py --report /tmp/result.json
No production configuration/credentials are read. Production export imports
unchanged first; ONLY disposable expressions/poll cadence are accelerated 12x.
The inner test uses actual HTTP polling, native Prometheus/LLD and event recovery.
"""
import argparse
import copy
import datetime
import gzip
import hashlib
import json
import os
from pathlib import Path
import secrets
import socket
import struct
import subprocess
import sys
import tempfile
import time
import urllib.request
import ssl
import uuid

ROOT=Path(__file__).resolve().parents[4]
PINS={
 'server':'zabbix/zabbix-server-pgsql:ubuntu-8.0.0@sha256:1bbfd3fec8fa61ab1dc9bd048b0e46935724d09de315d825300274632d3af5a7',
 'web':'zabbix/zabbix-web-nginx-pgsql:ubuntu-8.0.0@sha256:2f574332d548bc324ab7d5b96f93f3ff3d34ba7ca55edb7839a2dbba4dcb41ec',
 'db':'postgres:17.12-bookworm@sha256:1eff563f6c868b9b433566e9f3cf6e5c79fbd3b95bf70ec7277d376cdbfc50d7',
 'ksm':'registry.k8s.io/kube-state-metrics/kube-state-metrics:v2.18.0@sha256:1545919b72e3ae035454fc054131e8d0f14b42ef6fc5b2ad5c751cafa6b2130e',
 'fixture':'python:3.15-alpine@sha256:0f9552bb28711333da16915ec146f5e6bb44a7fdac9ced15dc17c2e0206346dd'}


def wait(fn,timeout=100):
    end=time.monotonic()+timeout
    while time.monotonic()<end:
        value=fn()
        if value:return value
        time.sleep(1)
    raise RuntimeError('Native fixture timed out')


def inner():
    work=Path('/fixture');prefix=os.environ['INFRA_FIXTURE_PREFIX'];session=None
    def api(method,params):
        body=json.dumps({'jsonrpc':'2.0','id':1,'method':method,'params':params}).encode()
        headers={'Content-Type':'application/json-rpc'}
        if session:headers['Authorization']='Bearer '+session
        req=urllib.request.Request('http://'+prefix+'-web:8080/api_jsonrpc.php',data=body,headers=headers)
        with urllib.request.urlopen(req,timeout=120) as r:d=json.load(r)
        if 'error' in d:raise RuntimeError(str(d['error']))
        return d['result']
    def ready():
        try:return api('apiinfo.version',{})=='8.0.0'
        except Exception:return False
    wait(ready)
    session=api('user.login',{'username':'Admin','password':'zabbix'})
    admin=api('user.get',{'filter':{'username':'Admin'}})[0]['userid']
    password=secrets.token_urlsafe(40)
    api('user.update',{'userid':admin,'current_passwd':'zabbix','passwd':password})
    session=None
    session=api('user.login',{'username':'Admin','password':password})
    rules={k:{'createMissing':True,'updateExisting':True} for k in ['template_groups','host_groups','templates','items','discoveryRules','triggers','valueMaps','templateDashboards']}
    rules['templateLinkage']={'createMissing':True} # deleteMissing is deliberately absent.
    def import_data(data):
        assert api('configuration.import',{'format':'json','source':json.dumps(data),'rules':rules})
    def template(name):return api('template.get',{'filter':{'host':name}})[0]['templateid']
    baseline=json.loads((work/'baseline.json').read_text()); candidate=json.loads((work/'template.json').read_text())
    import_data(baseline)
    group=api('hostgroup.create',{'name':'Disposable infrastructure'})['groupids'][0]
    old=template('Homelab Kubernetes Cluster state by HTTP')
    host=api('host.create',{'host':'Disposable infrastructure','groups':[{'groupid':group}],
                          'templates':[{'templateid':old}], 'macros':[{'macro':'{$KUBE.STATE.METRICS.URL}',
                          'value':'https://'+prefix+'-ksm:8080/metrics'}]})['hostids'][0]
    def items():return {i['key_']:i for i in api('item.get',{'hostids':[host],
                      'output':['itemid','key_','lastclock','lastvalue','state','error','status']})}
    old_items=items()
    api('item.update',[{'itemid':i['itemid'],'status':1} for k,i in old_items.items() if k not in ['kube.state.metrics','kube.node.count']])
    api('discoveryrule.update',[{'itemid':r['itemid'],'status':1} for r in api('discoveryrule.get',{'hostids':[host]})])
    api('trigger.update',[{'triggerid':t['triggerid'],'status':1} for t in api('trigger.get',{'hostids':[host]})])
    api('item.update',{'itemid':old_items['kube.state.metrics']['itemid'],'delay':'5s'})
    wait(lambda:int(items()['kube.state.metrics']['lastclock'])>0)
    wait(lambda:items()['kube.node.count']['lastvalue']=='8')
    (work/'baseline-marker').touch()
    wait(lambda:(work/'baseline-stats.json').exists())
    print('Existing Kubernetes parse/history baseline passed.',flush=True)
    seed=items()['kube.state.metrics'];node_hosts=api('host.create',[{'host':'Disposable retained node '+str(i),'groups':[{'groupid':group}]} for i in range(8)])['hostids']
    import_data(candidate) # Exact production export and dependencies must import.
    new=template('Homelab Infrastructure state by HTTP')
    api('host.update',{'hostid':host,'templates':[{'templateid':old},{'templateid':new}],
                      'macros':[{'macro':k,'value':'https://'+prefix+'-ksm:'+port+'/metrics'} for k,port in
                                [('{$KUBE.STATE.METRICS.URL}','8080'),('{$INFRA.STATE.URL}','8080')]]+
                               [{'macro':'{$INFRA.TELEMETRY.URL}','value':'https://'+prefix+'-fixture:8443/telemetry'}]})
    import_data(candidate)
    current=items()
    assert {k:v['itemid'] for k,v in old_items.items()}=={k:current[k]['itemid'] for k in old_items}
    assert api('history.get',{'history':4,'itemids':[seed['itemid']],'time_from':int(seed['lastclock'])})
    assert len(api('host.get',{'hostids':node_hosts}))==8
    # Scale only timing windows, not thresholds or policies, in this fixture.
    def accelerate(x):
        if isinstance(x,dict):
            return {k:('5s' if k=='delay' and v=='1m' else 'DISABLE_IMMEDIATELY' if k=='enabled_lifetime_type' and v=='DISABLE_AFTER' else accelerate(v)) for k,v in x.items()}
        if isinstance(x,list):return [accelerate(v) for v in x]
        if isinstance(x,str):return x.replace(',5m',',25s').replace(',3m',',15s').replace(',90s',',12s').replace(',1h',',60s').replace('>=60','>=12')
        return x
    import_data(accelerate(candidate))
    def problems():return api('problem.get',{'hostids':[host],'output':['eventid','name','severity','r_eventid'],'recent':False})
    def names():return [p['name'] for p in problems()]
    def control(**changes):
        data=json.loads((work/'control.json').read_text());data.update(changes)
        pending=work/'control.next';pending.write_text(json.dumps(data));pending.replace(work/'control.json')
    def mode(name):
        control(mode=name);print('Fixture phase:',name,flush=True)
    def await_value(key,expected):return wait(lambda:items().get(key,{}).get('lastvalue')==expected)
    def await_problem(text):return wait(lambda:any(text in n for n in names()),timeout=100)
    def recovered():wait(lambda:not names(),timeout=100)
    samples=[]
    presence='infra.backup.job.present["longhorn-system/default-weekly-system-backup"]'
    missing_job='default-weekly-system-backup: Expected CronJob missing'
    await_value(presence,'0');await_problem(missing_job)
    assert 'infra.backup.job.success["longhorn-system/default-weekly-system-backup"]' not in items()
    mode('healthy');await_value(presence,'1');recovered()
    samples.append({'case':'expected-cronjob-absent-at-first-import','fixedItemExistedBeforeDiscovery':True,'recovered':True})
    await_value('infra.volume.healthy["volume-0"]','1')
    wait(lambda:len([k for k in items() if k.startswith('infra.flux.ready[')])==59)
    # Allow one clean recovery window to establish native rate history.
    time.sleep(20);assert not names(),names()
    (work/'normal-marker').touch()
    wait(lambda:(work/'normal-stats.json').exists())
    print('Native discovery and additive identities passed.',flush=True)
    measured_start=time.monotonic()
    numeric_ids=[i['itemid'] for k,i in items().items() if k.startswith('infra.') and k not in ['infra.state.metrics','infra.ksm.telemetry']]
    start_rows=int(api('history.get',{'history':0,'itemids':numeric_ids,'countOutput':True}))
    baseline_cases=[
        ('faulted','volume-0: Faulted','infra.volume.faulted["volume-0"]','1'),
        ('degraded','volume-0: Degraded','infra.volume.degraded["volume-0"]','1'),
        ('generation','generation not reconciled','infra.flux.generation["Kustomization/flux-system/kustomization-0"]','2'),
        ('retention-failed','longhorn-latest-backup-retention: No successful','infra.backup.job.success["longhorn-system/longhorn-latest-backup-retention"]',None),
        ('old-backup','volume-0: Backup absent','infra.volume.last_backup["volume-0"]',None),
        ('missing-backup','volume-0: Backup absent','infra.volume.last_backup["volume-0"]',None),
        ('future-backup','volume-0: Backup absent','infra.volume.last_backup["volume-0"]',None),
        ('missing-field','volume-0: Volume health fields missing','infra.volume.healthy["volume-0"]',None),
        ('disk-full','disk-0: Below physical','infra.storage.disk.available["node-0/disk-0"]','100000000000'),
    ]
    for phase,text,key,value in ([] if os.environ.get('INFRA_FIXTURE_CORRECTIONS_ONLY') else baseline_cases):
        mode(phase)
        if value:await_value(key,value)
        await_problem(text)
        opened=problems();assert len(opened)==1,opened
        mode('healthy')
        if phase=='faulted':
            await_value(key,'0')
            assert any(text in n for n in names()),'Recovered before three fresh polls'
        if phase=='missing-field':await_value(key,'1')
        recovered()
        samples.append({'case':phase,'problems':[{'name':p['name'],'severity':p['severity'],'eventid':p['eventid']} for p in opened],'recovered':True})
    # Empty collections have family metadata but no series. Their absence must
    # not discard unrelated samples or mask the backup-specific problem.
    for phase in ['empty-archives','empty-optional-flux']:
        before=int(items()['infra.volume.healthy["volume-0"]']['lastclock'])
        mode(phase)
        if phase=='empty-archives':
            await_value('infra.backup.archive.ready','0');await_problem('archive missing or incomplete')
            assert len(names())==1,names()
        else:
            time.sleep(20);assert not names(),names()
        assert int(items()['infra.volume.healthy["volume-0"]']['lastclock'])>before
        mode('healthy');recovered()
        samples.append({'case':phase,'unrelatedStateContinued':True,'recovered':True})
    mode('missing-cronjob');await_value(presence,'0');await_problem(missing_job)
    # Fixture-only immediate LLD disable: the fixed presence item remains enabled
    # and the event remains open after the discovered job has been disabled.
    lost='infra.backup.job.success["longhorn-system/default-weekly-system-backup"]'
    wait(lambda:items()[lost]['status']=='1',timeout=120)
    assert items()[presence]['status']=='0' and any(missing_job in n for n in names())
    mode('healthy');await_value(presence,'1');recovered()
    samples.append({'case':'expected-cronjob-deleted-past-lld-disable','fixedItemRemainedEnabled':True,'recovered':True})
    # Backup target is the native parent for archive completion.
    mode('target-down');await_problem('Backup target unavailable')
    mode('target-and-archive');time.sleep(20)
    assert names()==['Longhorn: Backup target unavailable'],names()
    mode('healthy');recovered()
    samples.append({'case':'backup-target-dependency','onlyParentOpened':True,'recovered':True})
    # Watch failures leave the old KSM values responding. Native error counters
    # invalidate confidence and suppress a newly faulted dependent condition.
    mode('source-error');await_problem('State telemetry unavailable')
    source_clock=int(items()['infra.state.metrics']['lastclock']);time.sleep(6)
    assert int(items()['infra.state.metrics']['lastclock'])>source_clock
    mode('faulted');await_value('infra.volume.faulted["volume-0"]','1')
    assert not any('volume-0: Faulted' in n for n in names()),names()
    mode('healthy');recovered()
    samples.append({'case':'cached-state-watch-error-dependency','cachedHttpContinued':True,'childSuppressed':True,'recovered':True})
    # Malformed/missing telemetry must never become a clean zero. Existing child
    # events stay open while their own state heals and cached HTTP keeps moving.
    for scenario in ['build-only','missing-list','missing-watch','missing-resource','malformed-counter','malformed-error','nonfinite-counter']:
        mode('faulted');await_problem('volume-0: Faulted')
        old_rates={k:int(items()[k]['lastclock']) for k in ['infra.ksm.list.errors','infra.ksm.watch.errors']}
        before=int(items()['infra.state.metrics']['lastclock'])
        control(telemetry=scenario);print('Telemetry phase:',scenario,flush=True)
        wait(lambda:items()['infra.ksm.telemetry']['state']=='1')
        time.sleep(14)
        # Capture clocks after the last in-flight valid poll, then prove they stop.
        stopped={k:int(items()[k]['lastclock']) for k in old_rates}
        mode('healthy');await_value('infra.volume.faulted["volume-0"]','0')
        time.sleep(20)
        assert any('volume-0: Faulted' in n for n in names()),names()
        assert stopped=={k:int(items()[k]['lastclock']) for k in stopped}
        assert int(items()['infra.state.metrics']['lastclock'])>before
        await_problem('State telemetry unavailable')
        control(telemetry='healthy')
        wait(lambda:all(int(items()[k]['lastclock'])>stopped[k] for k in stopped))
        recovered()
        samples.append({'case':'telemetry-'+scenario,'cachedHttpContinued':True,'ratesStopped':True,'childRecoveryBlocked':True,'recovered':True})
    # A fresh master cannot substitute for fresh valid dependent rate samples.
    mode('faulted');await_problem('volume-0: Faulted')
    rate=api('item.get',{'templateids':[new],'filter':{'key_':'infra.ksm.watch.errors'}})[0]
    api('item.update',{'itemid':rate['itemid'],'preprocessing':[{'type':12,'params':'$.missing','error_handler':0,'error_handler_params':''},
                                                            {'type':10,'params':'','error_handler':0,'error_handler_params':''}]})
    wait(lambda:items()['infra.ksm.watch.errors']['state']=='1');time.sleep(14)
    before=int(items()['infra.ksm.telemetry']['lastclock'])
    mode('healthy');await_value('infra.volume.faulted["volume-0"]','0');time.sleep(20)
    assert int(items()['infra.ksm.telemetry']['lastclock'])>before
    assert any('volume-0: Faulted' in n for n in names()),names()
    await_problem('State telemetry unavailable')
    import_data(accelerate(candidate));recovered()
    samples.append({'case':'missing-dependent-rate-with-fresh-master','childRecoveryBlocked':True,'recovered':True})
    # Seed real errors, then reset counters without a process identity change.
    mode('source-error');await_problem('State telemetry unavailable')
    wait(lambda:float(items()['infra.ksm.watch.counter']['lastvalue'])>0)
    mode('healthy');recovered() # Let earlier positive error-rate samples expire.
    control(telemetry='reset-errors')
    await_value('infra.ksm.watch.counter','0')
    await_problem('State telemetry unavailable')
    recovered()
    rate_item=items()['infra.ksm.watch.errors']
    assert float(rate_item['lastvalue'])==0
    assert all(float(h['value'])>=0 for h in api('history.get',{'history':0,'itemids':[rate_item['itemid']]}))
    samples.append({'case':'counter-reset','resetInvalidatedRecoveryWindow':True,'negativeRateNotStored':True,'recovered':True})
    control(telemetry='healthy');recovered()
    # Restart the actual pinned exporter; keep the native template and history.
    old_start=items()['infra.ksm.started']['lastvalue']
    (work/'restart-request').touch();wait(lambda:(work/'restart-done').exists())
    wait(lambda:items()['infra.ksm.started']['lastvalue']!=old_start)
    await_problem('State telemetry unavailable');recovered()
    samples.append({'case':'pinned-exporter-restart','processIdentityChanged':True,'recovered':True})
    # Native server item.test validates actual Prometheus parser and failures.
    ctx=ssl.create_default_context(cafile='/fixture/tls.crt')
    def body(port):
        with urllib.request.urlopen('https://'+prefix+'-ksm:'+str(port)+'/metrics',context=ctx) as r:return r.read().decode()
    raw=body(8080);telemetry=body(8081)
    def test(value,steps):
        data=json.dumps({'request':'item.test','sid':session,'data':{'item':{'value':value,'value_type':4,'steps':steps},'options':{'single':False,'state':0}}}).encode()
        with socket.create_connection((prefix+'-server',10051),timeout=20) as s:
            s.sendall(b'ZBXD\1'+struct.pack('<Q',len(data))+data)
            def receive(n):
                result=b''
                while len(result)<n:
                    part=s.recv(n-len(result))
                    if not part:raise RuntimeError('Native item.test ended early')
                    result+=part
                return result
            header=receive(13);return json.loads(receive(struct.unpack('<Q',header[5:])[0]))
    parser_cases=[]
    # Exact exported regular item preprocessing, no Python replacement parser.
    types={'MATCHES_REGEX':14,'PROMETHEUS_PATTERN':22,'PROMETHEUS_TO_JSON':23,'CHANGE_PER_SECOND':10,'JAVASCRIPT':21,'JSONPATH':12}
    masters=[i for i in candidate['zabbix_export']['templates'][0]['items'] if i['type']=='HTTP_AGENT']
    for source in masters:
        steps=[{'type':types[s['type']],'params':'\n'.join(s.get('parameters',[])),'error_handler':0,'error_handler_params':''} for s in source['preprocessing']]
        source_body=telemetry if source['key']=='infra.ksm.telemetry' else raw
        ok=test(source_body,steps);assert 'error' not in ok.get('data',{}).get('preprocessing',{}),ok
        for label,bad in [('empty',''),('html','<html>ok</html>')]:
            result=test(bad,steps);assert 'error' in json.dumps(result),result
            parser_cases.append(source['key']+':'+label)
    count=len(items())
    events=api('event.get',{'hostids':[host],'output':['eventid','name','value','clock'],'filter':{'value':1},'selectRelatedObject':['priority']})
    result={'status':'verified','nativeVersion':'8.0.0','ksmVersion':'2.18.0',
            'caseSelection':'review corrections' if os.environ.get('INFRA_FIXTURE_CORRECTIONS_ONLY') else 'all',
            'timing':'Disposable only: 5-second polls; 25/15/12-second problem/recovery/freshness windows. Exact export imported before acceleration. Production timing not measured.',
            'discoveryTiming':'Production retains one-hour LLD disable and 30-day history retention. Fixture uses immediate disable to qualify persistent fixed presence items after LLD loss.',
            'identity':{'existingItemsRetained':len(old_items),'seedHistoryRetained':True,'eightNodeHostsRetained':True,'additiveReimport':True},
            'cases':samples,'nativeParserCases':parser_cases,'retainedHostItemCount':count,
            'enabledInfrastructureNumericItems':sum(i['key_'].startswith('infra.') and i['status']=='0' and i['key_'] not in ['infra.state.metrics','infra.ksm.telemetry'] for i in items().values()),
            'nominalAddedVPS':sum(i['key_'].startswith('infra.') and i['status']=='0' and i['key_'] not in ['infra.state.metrics','infra.ksm.telemetry'] for i in items().values())/60,
            'remainingProblems':names(),'problemEvents':len(events),
            'numericHistoryMeasurement':{'elapsedSeconds':round(time.monotonic()-measured_start,2),'startingRows':start_rows,
             'endingRows':int(api('history.get',{'history':0,'itemids':numeric_ids,'countOutput':True}))},
            'syntheticCohort':{'fluxObjects':59,'volumes':47,'nodes':8,'disks':8,'backupCronJobs':4}}
    (work/'result.json').write_text(json.dumps(result,indent=2)+'\n')
    print('Native infrastructure cases passed.',flush=True)


def host(report,corrections_only=False):
    import yaml
    sys.path.insert(0,str(ROOT/'scripts/zabbix'))
    import build_infrastructure_profile as profile
    import build_kubernetes_profile as inventory
    prefix='zi-'+uuid.uuid4().hex[:8];names=[]
    def command(argv,**kwargs):
        result=subprocess.run(argv,capture_output=True,timeout=180,**kwargs)
        if result.returncode:raise RuntimeError('Disposable command failed: '+str(result.stderr.decode()[-1800:]))
        return result.stdout.decode()
    with tempfile.TemporaryDirectory(prefix='zabbix-infrastructure-') as directory:
        work=Path(directory);work.chmod(0o755)
        values=yaml.safe_load((ROOT/'infra/zabbix/infrastructure/collector-values.yaml').read_text())
        (work/'config.yaml').write_text(yaml.safe_dump(values['customResourceState']['config'],sort_keys=False))
        (work/'template.json').write_text(json.dumps(profile.build()))
        (work/'baseline.json').write_text(json.dumps(inventory.build(gzip.decompress((ROOT/'scripts/tests/fixtures/zabbix/template_kubernetes_cluster-8.0.0.yaml.gz').read_bytes()))[0]))
        (work/'control.json').write_text('{"mode":"missing-cronjob"}')
        (work/'web.yaml').write_text('tls_server_config:\n  cert_file: /fixture/tls.crt\n  key_file: /fixture/tls.key\n')
        (work/'kubeconfig').write_text(yaml.safe_dump({'apiVersion':'v1','kind':'Config','clusters':[{'name':'fixture','cluster':{'server':'https://'+prefix+'-fixture:8443','certificate-authority':'/fixture/tls.crt'}}],
           'contexts':[{'name':'fixture','context':{'cluster':'fixture','user':'fixture'}}],'current-context':'fixture','users':[{'name':'fixture','user':{'token':'disposable-fixture-only'}}]}))
        command(['openssl','req','-x509','-newkey','rsa:2048','-nodes','-days','1','-subj','/CN='+prefix+'-fixture','-addext','subjectAltName=DNS:'+prefix+'-fixture,DNS:'+prefix+'-ksm',
                 '-keyout',str(work/'tls.key'),'-out',str(work/'tls.crt')])
        (work/'tls.key').chmod(0o644) # Disposable fixture identity only; removed on exit.
        try:
            command(['docker','network','create','--internal',prefix])
            def run(kind,args):
                name=prefix+'-'+kind;names.append(name)
                return command(['docker','run','-d','--name',name,'--network',prefix,*args])
            run('db',['-e','POSTGRES_HOST_AUTH_METHOD=trust','-e','POSTGRES_USER=zabbix','-e','POSTGRES_DB=zabbix',PINS['db']])
            def db_ready():
                return subprocess.run(['docker','exec',prefix+'-db','pg_isready','-U','zabbix'],capture_output=True).returncode==0
            wait(db_ready)
            common=['-e','DB_SERVER_HOST='+prefix+'-db','-e','POSTGRES_USER=zabbix','-e','POSTGRES_PASSWORD=disposable-fixture-only','-e','POSTGRES_DB=zabbix']
            run('server',[*common,'-e','ZBX_ENABLEGLOBALSCRIPTS=0','-e','ZBX_CACHEUPDATEFREQUENCY=5','-v',str(work/'tls.crt')+':/var/lib/zabbix/ssl/ssl_ca/fixture.crt:ro',PINS['server']])
            run('web',[*common,'-e','ZBX_SERVER_HOST='+prefix+'-server',PINS['web']])
            mounts=['-v',directory+':/fixture','-v',str(ROOT)+':/repo:ro']
            run('fixture',[*mounts,'-e','INFRA_FIXTURE_PREFIX='+prefix,PINS['fixture'],'python','/repo/scripts/tests/fixtures/zabbix/infrastructure_sources.py'])
            time.sleep(2)
            run('ksm',['-v',directory+':/fixture:ro',PINS['ksm'],'--kubeconfig=/fixture/kubeconfig','--resources=cronjobs,nodes',
                       '--custom-resource-state-config-file=/fixture/config.yaml','--tls-config=/fixture/web.yaml'])
            process=subprocess.Popen(['docker','exec','-e','INFRA_FIXTURE_PREFIX='+prefix,'-e','INFRA_FIXTURE_CORRECTIONS_ONLY='+('1' if corrections_only else ''),prefix+'-fixture','python','/repo/scripts/tests/fixtures/zabbix/qualify_infrastructure.py','--inside'])
            snapshots={}
            while process.poll() is None:
                if (work/'restart-request').exists() and not (work/'restart-done').exists():
                    command(['docker','restart',prefix+'-ksm'])
                    (work/'restart-done').touch()
                for stage in ('baseline','normal'):
                    if (work/(stage+'-marker')).exists() and stage not in snapshots:
                        stats=command(['docker','stats','--no-stream','--format','{{json .}}',*[prefix+'-'+n for n in ['ksm','server','web','db']]])
                        snapshots[stage]={'observedAt':datetime.datetime.now(datetime.timezone.utc).isoformat(),
                            'containers':[{k:(d[k].removeprefix(prefix+'-') if k=='Name' else d[k]) for k in ['Name','CPUPerc','MemUsage']} for d in [json.loads(line) for line in stats.splitlines()]],
                            'databaseBytes':int(command(['docker','exec',prefix+'-db','psql','-U','zabbix','-d','zabbix','-At','-c','SELECT pg_database_size(current_database());']).strip())}
                        (work/(stage+'-stats.json')).write_text(json.dumps(snapshots[stage]))
                time.sleep(1)
            if process.returncode:raise RuntimeError('Native qualification failed; fixture cleaned')
            result=json.loads((work/'result.json').read_text())
            result['images']=PINS
            result['resourceSnapshots']=snapshots
            result['databaseBytes']=int(command(['docker','exec',prefix+'-db','psql','-U','zabbix','-d','zabbix','-At','-c','SELECT pg_database_size(current_database());']).strip())
            report.write_text(json.dumps(result,indent=2)+'\n')
        finally:
            for name in reversed(names):subprocess.run(['docker','rm','-fv',name],capture_output=True)
            subprocess.run(['docker','network','rm',prefix],capture_output=True)


if __name__=='__main__':
    parser=argparse.ArgumentParser(description=__doc__);parser.add_argument('--report',type=Path);parser.add_argument('--inside',action='store_true')
    parser.add_argument('--corrections-only',action='store_true',help='Skip the nine unchanged baseline failure cases; retain import/identity, review corrections and source/target dependencies.')
    args=parser.parse_args()
    if args.inside:inner()
    elif args.report:host(args.report,args.corrections_only)
    else:parser.error('--report is required')
