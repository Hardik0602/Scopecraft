// Client Script: Acme Widgets - recalc on cost center change
// Table: x_acme_widget_order   Type: onChange   Field: u_acme_cost_center
function onChange(control, oldValue, newValue, isLoading, isTemplate) {
    if (isLoading || newValue === '') {
        return;
    }
    var ga = new GlideAjax('x_acme_widget.AcmeWidgetUtils');
    ga.addParam('sysparm_name', 'getOrderTotal');
    ga.addParam('sysparm_order_id', g_form.getUniqueValue());
    ga.getXMLAnswer(function(answer) {
        g_form.setValue('u_acme_priority', answer > 50 ? 1 : 3);
        g_form.addInfoMessage('AcmeLink total updated');
    });
}
