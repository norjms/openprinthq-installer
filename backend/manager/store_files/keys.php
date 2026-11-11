<?php
global $wpdb;
$table = $wpdb->prefix . 'woocommerce_api_keys';
$wpdb->delete($table, array('description' => getenv('AHI_KEY_DESCRIPTION')));
$ck = getenv('AHI_CK');
$wpdb->insert($table, array(
    'user_id' => (int) get_user_by('login', getenv('AHI_ADMIN_USER'))->ID,
    'description' => getenv('AHI_KEY_DESCRIPTION'),
    'permissions' => 'read_write',
    'consumer_key' => wc_api_hash($ck),
    'consumer_secret' => getenv('AHI_CS'),
    'truncated_key' => substr($ck, -7),
));
$store = WC_Data_Store::load('webhook');
foreach ($store->search_webhooks(array('search' => getenv('AHI_WEBHOOK_PREFIX'), 'limit' => -1)) as $id) {
    $old = wc_get_webhook($id);
    if ($old && strpos($old->get_name(), getenv('AHI_WEBHOOK_PREFIX') . ' ') === 0) {
        $old->delete(true);
    }
}
foreach (explode(',', getenv('AHI_WEBHOOK_TOPICS')) as $topic) {
    $hook = new WC_Webhook();
    $hook->set_name(getenv('AHI_WEBHOOK_PREFIX') . ' ' . $topic);
    $hook->set_user_id((int) get_user_by('login', getenv('AHI_ADMIN_USER'))->ID);
    $hook->set_topic($topic);
    $hook->set_delivery_url(getenv('AHI_HOOK_URL'));
    $hook->set_secret(getenv('AHI_WEBHOOK_SECRET'));
    $hook->set_api_version('wp_api_v3');
    $hook->set_status('active');
    $hook->save();
}
echo "AHI-KEYS-OK\n";
