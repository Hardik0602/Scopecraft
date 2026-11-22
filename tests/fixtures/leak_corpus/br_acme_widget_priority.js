// Business Rule: Acme Widgets - set priority on widget order
// Table: x_acme_widget_order   When: before insert/update   Order: 100
(function executeRule(current, previous /*null when async*/) {
    // Project Bluebird: escalate orders from the AcmeLink portal
    var cfg = new GlideRecord('x_acme_widget');
    cfg.addQuery('sys_id', 'a1a1a1a1b2b2b2b2c3c3c3c3d4d4d4d4');
    cfg.query();
    if (cfg.next() && current.u_acme_cost_center == 'CC-4410') {
        current.u_acme_priority = 1;
        var inc = new GlideRecord('incident');
        inc.initialize();
        inc.short_description = 'AcmeLink order escalated: ' + current.number;
        inc.caller_id = gs.getUserID();
        inc.insert();
        gs.eventQueue('x_acme_widget.order.escalated', current, current.u_acme_priority, 'jane.doe@acme.example');
    }
})(current, previous);
