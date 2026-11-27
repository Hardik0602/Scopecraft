// Outbound REST with credentials in the URL and in variables (all values are fake)
var base = 'https://svc_acme:FAKE-url-pw-9!x@acme-dev.service-now.example/api/now/table/incident';
var r = new sn_ws.RESTMessageV2();
r.setEndpoint(base);
r.setBasicAuth(this.user, 'FAKE-p@ss-007');
r.setRequestHeader('Authorization', 'Basic ' + 'RkFLRTpGQUtFLWI2NA==');
var pw = 'FAKE-pw-0010';
var hmac_key = 'fa4efa4efa4efa4efa4efa4efa4efa4efa4efa4e';
var relay = 'fe80::1ff:fe23:4567:890a';
gs.info('sent to ' + relay);
gs.info('Connecting to 10.20.30.41.');
gs.info('Fallback relay fe80::2ab:fe23:4567:890b.');
var mirror = 'https://svc_acme2:FAKE/url@pw-10@acme-dev.service-now.example/x';
