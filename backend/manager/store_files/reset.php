<?php
$user = get_user_by('login', getenv('AHI_ADMIN_USER'));
$key = get_password_reset_key($user);
if (is_wp_error($key)) { fwrite(STDERR, $key->get_error_message()); exit(1); }
echo "AHI-LINK " . network_site_url('wp-login.php?action=rp&key=' . $key . '&login=' . rawurlencode($user->user_login), 'login') . "\n";
