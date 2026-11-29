#!/usr/bin/env python3
"""Synthetic Kubernetes API for the pinned KSM fixture; no production access.

Only GET, fixed disposable token, no request logging. Objects deliberately omit
URLs, errors, Secret references, annotations and application data.
"""
import datetime
import http.server
import json
import os
from pathlib import Path
import ssl
import time
import urllib.request
from urllib.parse import urlparse, parse_qs

KINDS=[('kustomize.toolkit.fluxcd.io','v1','Kustomization','kustomizations'),
       ('helm.toolkit.fluxcd.io','v2','HelmRelease','helmreleases'),
       *[('source.toolkit.fluxcd.io','v1',k,r) for k,r in [('GitRepository','gitrepositories'),('OCIRepository','ocirepositories'),('HelmRepository','helmrepositories')]],
       *[('longhorn.io','v1beta2',k,r) for k,r in [('Volume','volumes'),('Node','nodes'),('BackupTarget','backuptargets'),('SystemBackup','systembackups')]]]


def timestamp(seconds):
    return datetime.datetime.fromtimestamp(seconds,datetime.timezone.utc).isoformat().replace('+00:00','Z')


def objects(group,version,kind,mode):
    now=int(time.time())
    count={'Kustomization':27,'HelmRelease':20,'GitRepository':1,'OCIRepository':3,'HelmRepository':8,
           'Volume':47,'Node':8,'BackupTarget':1,'SystemBackup':1}[kind]
    values=[]
    for n in range(count):
        namespace='longhorn-system' if group=='longhorn.io' else 'flux-system'
        name=('default' if kind=='BackupTarget' else ('volume-' if kind=='Volume' else kind.lower()+'-')+str(n))
        meta={'name':name,'namespace':namespace,'generation':1,'resourceVersion':'1',
              'uid':kind+'-'+str(n),'creationTimestamp':timestamp(now-3600)}
        spec={}; status={}
        if group.endswith('fluxcd.io'):
            status={'conditions':[{'type':'Ready','status':'True'}],'observedGeneration':1}
            if mode in ['flux-failure','combined'] and kind=='Kustomization' and n==0:
                status['conditions'][0]['status']='False'
            if mode=='generation' and kind=='Kustomization' and n==0:
                meta['generation']=2
            if mode=='suspended' and kind=='Kustomization' and n==0:
                spec['suspend']=True
        elif kind=='Volume':
            spec={'numberOfReplicas':3}; status={'robustness':'healthy','state':'attached','lastBackupAt':timestamp(now-3600)}
            if n==46: # A preserved detached clone is expected, not an outage.
                status.update(state='detached',robustness='unknown')
            if n==0:
                if mode in ['faulted','combined']: status['robustness']='faulted'
                if mode=='degraded': status['robustness']='degraded'
                if mode=='missing-backup': status['lastBackupAt']=''
                if mode=='old-backup': status['lastBackupAt']=timestamp(now-9*86400)
                if mode=='future-backup': status['lastBackupAt']=timestamp(now+3600)
                if mode=='missing-field': status.pop('robustness')
        elif kind=='Node':
            status={'conditions':[{'type':'Ready','status':'True'}],
                    'diskStatus':{'disk-0':{'storageMaximum':1000000000000,'storageAvailable':500000000000}}}
            if mode=='disk-full' and n==0: status['diskStatus']['disk-0']['storageAvailable']=100000000000
        elif kind=='BackupTarget':
            status={'available':mode not in ['target-down','target-and-archive']}
        elif kind=='SystemBackup':
            status={'state':'Ready'};spec={'volumeBackupPolicy':'always'}
            if mode in ['archive-incomplete','target-and-archive']: status['state']='Error';meta['creationTimestamp']=timestamp(now-90000)
        values.append({'apiVersion':group+'/'+version,'kind':kind,'metadata':meta,'spec':spec,'status':status})
    if ((mode=='missing-flux' and group.endswith('fluxcd.io')) or
        (mode=='empty-optional-flux' and kind in ['OCIRepository','HelmRepository']) or
        (mode=='empty-archives' and kind=='SystemBackup')):
        return []
    return values


def core(kind,mode):
    if kind=='nodes':
        return [{'apiVersion':'v1','kind':'Node','metadata':{'name':'node-'+str(n),'uid':'node-'+str(n),'creationTimestamp':timestamp(time.time()-3600)},
                 'status':{'nodeInfo':{'systemUUID':'fixture-'+str(n)}}} for n in range(8)]
    result=[];now=time.time()
    for ns,name in [('longhorn-system','longhorn-latest-backup-retention'),('longhorn-system','default-weekly-system-backup'),
                    ('gitea','gitea-cold-backup'),('immich','restic-immich-photos')]:
        if mode=='missing-cronjob' and name=='default-weekly-system-backup':continue
        failed=mode in ['retention-failed','combined'] and name=='longhorn-latest-backup-retention'
        result.append({'apiVersion':'batch/v1','kind':'CronJob','metadata':{'namespace':ns,'name':name,'uid':name},
                       'spec':{'schedule':'0 5 * * 0','suspend':False,'concurrencyPolicy':'Forbid'},
                       'status':{'lastScheduleTime':timestamp(now-(90000 if failed else 3600)),
                                 'lastSuccessfulTime':timestamp(now-(49*86400 if failed else 1800))}})
    return result


class Handler(http.server.BaseHTTPRequestHandler):
    def log_message(self,*args): pass
    def do_GET(self):
        # Disposable fault injection only. Production still polls KSM directly.
        if self.path=='/telemetry':
            ctx=ssl.create_default_context(cafile='/fixture/tls.crt')
            with urllib.request.urlopen('https://'+os.environ['INFRA_FIXTURE_PREFIX']+'-ksm:8081/metrics',context=ctx,timeout=10) as r:
                lines=r.read().decode().splitlines()
            scenario=json.loads(Path('/fixture/control.json').read_text()).get('telemetry','healthy')
            if scenario=='build-only':lines=[s for s in lines if s.startswith('kube_state_metrics_build_info')]
            if scenario in ['missing-list','missing-watch']:
                lines=[s for s in lines if not s.startswith('kube_state_metrics_'+scenario.removeprefix('missing-')+'_total')]
            if scenario=='missing-resource':
                lines=[s for s in lines if not (s.startswith('kube_state_metrics_watch_total') and 'CronJob' in s)]
            if scenario=='malformed-counter':
                lines=[s.rsplit(' ',1)[0]+' broken' if s.startswith('kube_state_metrics_watch_total') else s for s in lines]
            if scenario=='malformed-error':
                lines.append('kube_state_metrics_watch_total{resource="*v1.Node",result="error"} broken')
            if scenario=='nonfinite-counter':
                lines=[s.rsplit(' ',1)[0]+' NaN' if s.startswith('kube_state_metrics_list_total') else s for s in lines]
            if scenario=='reset-errors':
                lines=[s.rsplit(' ',1)[0]+' 0' if s.startswith(('kube_state_metrics_list_total','kube_state_metrics_watch_total')) and 'result="error"' in s else s for s in lines]
            body=('\n'.join(lines)+'\n').encode()
            self.send_response(200);self.send_header('Content-Type','text/plain')
            self.send_header('Content-Length',str(len(body)));self.end_headers();self.wfile.write(body);return
        if self.headers.get('Authorization') != 'Bearer disposable-fixture-only':
            self.send_error(401);return
        mode=json.loads(Path('/fixture/control.json').read_text())['mode']
        if mode=='source-error':
            self.send_error(503);return
        parsed=urlparse(self.path); p=parsed.path
        if parse_qs(parsed.query).get('watch')==['true']:
            self.send_response(200); self.end_headers()
            if 'customresourcedefinitions' in p:
                time.sleep(20);return
            previous={}
            try:
                for revision in range(1,21):
                    mode=json.loads(Path('/fixture/control.json').read_text())['mode']
                    if mode=='source-error':return
                    match=next(((g,v,k,r) for g,v,k,r in KINDS if p=='/apis/'+g+'/'+v+'/'+r),None)
                    values=objects(*match[:3],mode) if match else core(p.split('/')[-1],mode)
                    current={x['metadata']['name']:x for x in values}
                    events=[('MODIFIED',x) for x in values]+[('DELETED',x) for n,x in previous.items() if n not in current]
                    for event,obj in events:
                        obj['metadata']['resourceVersion']=str(int(time.time()*1000)+revision)
                        self.wfile.write((json.dumps({'type':event,'object':obj})+'\n').encode())
                    self.wfile.flush();previous=current;time.sleep(1)
            except (BrokenPipeError,ConnectionResetError):pass
            return
        if p=='/version': data={'major':'1','minor':'34','gitVersion':'v1.34.1'}
        elif p=='/api': data={'kind':'APIVersions','versions':['v1'],'serverAddressByClientCIDRs':[]}
        elif p=='/apis':
            groups={g:{'name':g,'versions':[{'groupVersion':g+'/'+v,'version':v}],
                       'preferredVersion':{'groupVersion':g+'/'+v,'version':v}} for g,v,_,_ in KINDS}
            groups['apiextensions.k8s.io']={'name':'apiextensions.k8s.io','versions':[{'groupVersion':'apiextensions.k8s.io/v1','version':'v1'}],
                                         'preferredVersion':{'groupVersion':'apiextensions.k8s.io/v1','version':'v1'}}
            data={'kind':'APIGroupList','groups':list(groups.values())}
        elif p=='/apis/apiextensions.k8s.io/v1/customresourcedefinitions':
            data={'apiVersion':'apiextensions.k8s.io/v1','kind':'CustomResourceDefinitionList','metadata':{'resourceVersion':'1'},
                  'items':[{'apiVersion':'apiextensions.k8s.io/v1','kind':'CustomResourceDefinition',
                            'metadata':{'name':r+'.'+g,'resourceVersion':'1'},
                            'spec':{'group':g,'scope':'Namespaced','names':{'kind':k,'plural':r,'singular':r[:-1]},
                                    'versions':[{'name':v,'served':True,'storage':True}]}} for g,v,k,r in KINDS]}
        elif p in ['/api/v1/nodes','/apis/batch/v1/cronjobs']:
            kind=p.split('/')[-1];data={'kind':'NodeList' if kind=='nodes' else 'CronJobList','apiVersion':'v1' if kind=='nodes' else 'batch/v1',
                                       'metadata':{'resourceVersion':'1'},'items':core(kind,mode)}
        else:
            match=next(((g,v,k,r) for g,v,k,r in KINDS if p=='/apis/'+g+'/'+v+'/'+r),None)
            if match:
                g,v,k,r=match; data={'apiVersion':g+'/'+v,'kind':k+'List','metadata':{'resourceVersion':'1'},'items':objects(g,v,k,mode)}
            else:
                match=[(g,v,k,r) for g,v,k,r in KINDS if p=='/apis/'+g+'/'+v]
                if p=='/apis/apiextensions.k8s.io/v1':match=[('apiextensions.k8s.io','v1','CustomResourceDefinition','customresourcedefinitions')]
                data={'kind':'APIResourceList','groupVersion':p.removeprefix('/apis/'),
                      'resources':[{'name':r,'singularName':r[:-1],'namespaced':k!='CustomResourceDefinition','kind':k,'verbs':['get','list','watch']} for g,v,k,r in match]}
        body=json.dumps(data).encode();self.send_response(200);self.send_header('Content-Type','application/json');self.end_headers();self.wfile.write(body)


if __name__=='__main__':
    server=http.server.ThreadingHTTPServer(('0.0.0.0',8443),Handler)
    ctx=ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER);ctx.load_cert_chain('/fixture/tls.crt','/fixture/tls.key')
    server.socket=ctx.wrap_socket(server.socket,server_side=True);server.serve_forever()
