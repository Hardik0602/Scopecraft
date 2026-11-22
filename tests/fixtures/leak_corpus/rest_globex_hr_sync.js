// Scheduled Script: Globex Corp HR case sync (outbound REST)
// Scope: x_globex_hr_case
var r = new sn_ws.RESTMessageV2();
r.setEndpoint('https://globex.example.internal/hr/v2/cases?since=2026-01-01');
r.setHttpMethod('get');
r.setRequestHeader('Authorization', 'Bearer FAKE.TOKEN.VALUE');
r.setRequestHeader('X-Globex-Tenant', 'globex-hr-prod');
var fallback = new sn_ws.RESTMessageV2();
fallback.setEndpoint('http://10.20.30.40:8443/hr/cases');
fallback.setBasicAuth('svc_globex_sync', 'FAKE-basic-pass-002');
var password = "FAKE-p@ss-001";
var resp = r.execute();
var body = JSON.parse(resp.getBody());
for (var i = 0; i < body.cases.length; i++) {
    var gr = new GlideRecord('x_globex_hr_case');
    gr.initialize();
    gr.u_globex_badge_id = body.cases[i].badge;
    gr.assigned_to = 'e5e5e5e5f6f6f6f6a7a7a7a7b8b8b8b8';
    gr.insert();
}
gs.info('Globex sync done for ' + body.cases.length + ' cases');
