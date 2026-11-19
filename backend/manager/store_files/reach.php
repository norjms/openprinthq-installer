<?php
/*
 * OpenPrintHQ: answers the installer's one-time check that customers can reach the store from the internet
 * (V2-STORE-12). Only the code the installer keeps, before it expires, is answered; anything else is a 404.
 */
add_action('init', function () {
    if (!isset($_GET['artisanhub-reach'])) {
        return;
    }
    $token = (string) get_option('ahi_reach_token', '');
    $given = (string) wp_unslash($_GET['artisanhub-reach']);
    if ($token === '' || !hash_equals($token, $given) || time() > (int) get_option('ahi_reach_expires', 0)) {
        status_header(404);
        exit;
    }
    // Through Cloudflare (a tunnel, or a proxied DNS record) the request carries Cloudflare's ray ID.
    $via = isset($_SERVER['HTTP_CF_RAY']) ? 'cloudflare' : 'direct';
    update_option('ahi_reach_seen', $token . ' ' . $via, false);
    nocache_headers();
    header('Content-Type: text/plain; charset=utf-8');
    echo "OpenPrintHQ: the store received this check from outside your network.\n";
    exit;
}, 0);
