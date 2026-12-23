<?php
/**
 * Plugin Name: OpenPrintHQ sign-in
 * Description: The store's administrator signs in with their OpenPrintHQ login (B36): the same login and password as
 * the hub, through the installation's own sign-in (Authelia, OpenID Connect with PKCE). Their WordPress password
 * is not used. Shoppers keep their own store accounts and sign in as before. The settings come from the container's
 * environment, so nothing secret is stored in WordPress.
 * License: GPL-2.0-or-later
 * License URI: https://www.gnu.org/licenses/old-licenses/gpl-2.0.html
 */

if (!defined('ABSPATH')) {
    exit;
}

const AHI_SSO_PATH = '/artisanhub-sign-in';
const AHI_SSO_CALLBACK = '/artisanhub-sign-in/callback';

function ahi_sso_conf()
{
    $issuer = getenv('AHI_SSO_ISSUER');
    $id = getenv('AHI_SSO_CLIENT_ID');
    $secret = getenv('AHI_SSO_CLIENT_SECRET');
    if (!$issuer || !$id || !$secret) {
        return null;
    }
    return ['issuer' => rtrim($issuer, '/'), 'id' => $id, 'secret' => $secret];
}

/* The administrator WordPress made at install, whose login is the owner's OpenPrintHQ login. */
function ahi_sso_admin()
{
    return (string) get_option('artisanhub_sso_admin', '');
}

function ahi_sso_redirect_uri()
{
    return home_url(AHI_SSO_CALLBACK);
}

/* Authelia's endpoints, from its discovery document, kept for an hour. */
function ahi_sso_endpoints($conf)
{
    $cached = get_transient('ahi_sso_endpoints');
    if (is_array($cached)) {
        return $cached;
    }
    $r = wp_remote_get($conf['issuer'] . '/.well-known/openid-configuration', ['timeout' => 15]);
    if (is_wp_error($r) || wp_remote_retrieve_response_code($r) !== 200) {
        return null;
    }
    $d = json_decode(wp_remote_retrieve_body($r), true);
    if (!is_array($d) || ($d['issuer'] ?? '') !== $conf['issuer']) {
        return null;
    }
    $e = [
        'authorize' => $d['authorization_endpoint'] ?? '',
        'token' => $d['token_endpoint'] ?? '',
        'userinfo' => $d['userinfo_endpoint'] ?? '',
    ];
    if (!$e['authorize'] || !$e['token'] || !$e['userinfo']) {
        return null;
    }
    set_transient('ahi_sso_endpoints', $e, HOUR_IN_SECONDS);
    return $e;
}

function ahi_sso_b64url($raw)
{
    return rtrim(strtr(base64_encode($raw), '+/', '-_'), '=');
}

function ahi_sso_fail($message)
{
    wp_safe_redirect(add_query_arg('artisanhub_sign_in', rawurlencode($message), wp_login_url()));
    exit;
}

function ahi_sso_start($conf)
{
    $e = ahi_sso_endpoints($conf);
    if (!$e) {
        ahi_sso_fail('The OpenPrintHQ sign-in is not answering. Try again in a moment.');
    }
    $state = ahi_sso_b64url(random_bytes(32));
    $verifier = ahi_sso_b64url(random_bytes(48));
    $back = isset($_GET['redirect_to']) ? wp_validate_redirect(wp_unslash($_GET['redirect_to']), admin_url()) : admin_url();
    // Kept on the server for ten minutes, by a hash of the state the browser carries.
    set_transient('ahi_sso_' . hash('sha256', $state), ['verifier' => $verifier, 'back' => $back], 10 * MINUTE_IN_SECONDS);
    $url = add_query_arg(array_map('rawurlencode', [
        'response_type' => 'code',
        'client_id' => $conf['id'],
        'redirect_uri' => ahi_sso_redirect_uri(),
        'scope' => 'openid profile email groups',
        'state' => $state,
        'code_challenge' => ahi_sso_b64url(hash('sha256', $verifier, true)),
        'code_challenge_method' => 'S256',
    ]), $e['authorize']);
    wp_redirect($url);
    exit;
}

function ahi_sso_callback($conf)
{
    $state = isset($_GET['state']) ? (string) wp_unslash($_GET['state']) : '';
    $code = isset($_GET['code']) ? (string) wp_unslash($_GET['code']) : '';
    if ($state === '' || $code === '') {
        ahi_sso_fail('The sign-in was cancelled or did not finish.');
    }
    $key = 'ahi_sso_' . hash('sha256', $state);
    $saved = get_transient($key);
    delete_transient($key);   // each state works once
    if (!is_array($saved)) {
        ahi_sso_fail('The sign-in took too long or was already used. Start again.');
    }
    $e = ahi_sso_endpoints($conf);
    if (!$e) {
        ahi_sso_fail('The OpenPrintHQ sign-in is not answering. Try again in a moment.');
    }
    $token = wp_remote_post($e['token'], [
        'timeout' => 15,
        'headers' => ['Authorization' => 'Basic ' . base64_encode(rawurlencode($conf['id']) . ':' . rawurlencode($conf['secret']))],
        'body' => [
            'grant_type' => 'authorization_code',
            'code' => $code,
            'redirect_uri' => ahi_sso_redirect_uri(),
            'code_verifier' => $saved['verifier'],
        ],
    ]);
    $t = is_wp_error($token) ? null : json_decode(wp_remote_retrieve_body($token), true);
    if (!is_array($t) || empty($t['access_token'])) {
        ahi_sso_fail('The OpenPrintHQ sign-in did not accept this store. Ask whoever set it up to run the installer again.');
    }
    $info = wp_remote_get($e['userinfo'], [
        'timeout' => 15,
        'headers' => ['Authorization' => 'Bearer ' . $t['access_token']],
    ]);
    $who = is_wp_error($info) ? null : json_decode(wp_remote_retrieve_body($info), true);
    $login = is_array($who) ? (string) ($who['preferred_username'] ?? '') : '';
    if ($login === '') {
        ahi_sso_fail('The OpenPrintHQ sign-in did not say who you are.');
    }
    // Only a store account made for this login signs in: the store's administrator. Nobody gets an account here
    // just by having an OpenPrintHQ login.
    $user = get_user_by('login', $login);
    if (!$user) {
        ahi_sso_fail('There is no store account for ' . $login . '. Ask the store\'s owner.');
    }
    wp_set_current_user($user->ID);
    wp_set_auth_cookie($user->ID, false, is_ssl());
    do_action('wp_login', $user->user_login, $user);
    wp_safe_redirect($saved['back'] ?: admin_url());
    exit;
}

add_action('init', function () {
    $conf = ahi_sso_conf();
    if (!$conf) {
        return;
    }
    $path = rtrim((string) parse_url($_SERVER['REQUEST_URI'] ?? '', PHP_URL_PATH), '/');
    if ($path === AHI_SSO_PATH) {
        ahi_sso_start($conf);
    } elseif ($path === AHI_SSO_CALLBACK) {
        ahi_sso_callback($conf);
    }
}, 1);

/* The button on WordPress's sign-in page, and what went wrong if the last try failed. */
add_action('login_message', function ($message) {
    if (!ahi_sso_conf()) {
        return $message;
    }
    $back = isset($_GET['redirect_to']) ? '?redirect_to=' . rawurlencode(wp_unslash($_GET['redirect_to'])) : '';
    $html = '<p style="margin:0 0 16px"><a class="button button-primary button-large" style="width:100%;text-align:center"'
        . ' href="' . esc_url(home_url(AHI_SSO_PATH) . $back) . '">Sign in with OpenPrintHQ</a></p>'
        . '<p class="description" style="margin:0 0 16px">The store\'s staff use their OpenPrintHQ login. Customers sign in below.</p>';
    if (isset($_GET['artisanhub_sign_in'])) {
        $html .= '<div id="login_error" class="notice notice-error"><p>'
            . esc_html(wp_unslash($_GET['artisanhub_sign_in'])) . '</p></div>';
    }
    return $html . $message;
});

/* The administrator signs in only with OpenPrintHQ: a WordPress password for that account is refused, so the one
 * password is the OpenPrintHQ one, changed in the hub. */
add_filter('authenticate', function ($user, $username) {
    $admin = ahi_sso_admin();
    if (!ahi_sso_conf() || $admin === '' || !is_string($username) || $username === '') {
        return $user;
    }
    $who = is_email($username) ? get_user_by('email', $username) : get_user_by('login', $username);
    if ($who && $who->user_login === $admin) {
        return new WP_Error('artisanhub_sign_in', 'This account signs in with OpenPrintHQ. Use the button above.');
    }
    return $user;
}, 30, 2);

/* Its WordPress password is not offered for changing either: it is not the one that counts. (The installer's reset
 * link still opens; a password set there is refused above.) */
add_filter('show_password_fields', function ($show, $profileuser) {
    $admin = ahi_sso_admin();
    if (ahi_sso_conf() && $admin !== '' && $profileuser && $profileuser->user_login === $admin) {
        return false;
    }
    return $show;
}, 10, 2);
