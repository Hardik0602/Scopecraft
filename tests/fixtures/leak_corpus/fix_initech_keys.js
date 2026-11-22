// Fix Script: Initech integration bootstrap (DO NOT COMMIT REAL VALUES - these are fake)
var nvidiaKey = 'nvapi-FAKE000000000000000000000000000000000000000000000000000000';
var api_key = "FAKE-api-key-0003";
var client_secret = 'FAKE-client-secret-0004';
var privateKey = '-----BEGIN PRIVATE KEY-----\nFAKEKEYAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAA\n-----END PRIVATE KEY-----';
var cred = new GlideRecord('sys_user');
cred.addQuery('email', 'ops@initech.example');
cred.query();
gs.info('Initech bootstrap on 192.0.2.15 for ' + cred.getRowCount() + ' users');
