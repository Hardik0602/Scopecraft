// Script Include: AcmeWidgetUtils   API name: x_acme_widget.AcmeWidgetUtils
// Client callable: true   Accessible from: This application scope only
var AcmeWidgetUtils = Class.create();
AcmeWidgetUtils.prototype = Object.extendsObject(global.AbstractAjaxProcessor, {

    getOrderTotal: function() {
        var orderId = this.getParameter('sysparm_order_id');
        var gr = new GlideRecord('x_acme_widget_order');
        if (!gr.get(orderId)) {
            return '0';
        }
        var total = parseFloat(gr.getValue('u_acme_priority')) * 10;
        var task = new GlideRecord('task');
        task.addQuery('parent', orderId);
        task.query();
        while (task.next()) {
            total += 1;
        }
        return String(total);
    },

    // Internal endpoint for Project Bluebird reporting
    _reportUrl: 'https://acme-dev.service-now.example/api/x_acme_widget/report',

    type: 'AcmeWidgetUtils'
});
