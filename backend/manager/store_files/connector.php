<?php
/**
 * Plugin Name: OpenPrintHQ connector
 * Description: Glue between WooCommerce and OpenPrintHQ at __HUB_PUBLIC__: lets the store fetch product photos
 * from the hub and deliver order webhooks to it, shows the hub's link on products, and re-checks supply at
 * checkout. Placed by the OpenPrintHQ installer; it is replaced when the installer sets the store up again.
 * License: GPL-2.0-or-later
 * License URI: https://www.gnu.org/licenses/old-licenses/gpl-2.0.html
 */

if (!defined('ABSPATH')) {
    exit;
}

define('ARTISAN_HUB_HOST', '__HUB_HOST__');
define('ARTISAN_HUB_API', '__HUB_API__');

/* The hub can resolve to a private address (on the installation's own network, or the LAN). WordPress refuses
 * private addresses for media sideloads and webhook delivery, so trust exactly the hub's names. */
function artisan_hub_hosts() {
    return array_filter(array(ARTISAN_HUB_HOST, parse_url(ARTISAN_HUB_API, PHP_URL_HOST)));
}
add_filter('http_request_host_is_external', function ($external, $host) {
    return in_array($host, artisan_hub_hosts(), true) ? true : $external;
}, 10, 2);

/* A hub used only at home has a certificate from the installation's own authority: requests to it use a bundle
 * that adds it (written by the installer next to this plugin's folder). */
add_filter('http_request_args', function ($args, $url) {
    $bundle = WP_CONTENT_DIR . '/__CA_BUNDLE__';
    if (file_exists($bundle) && in_array(parse_url($url, PHP_URL_HOST), artisan_hub_hosts(), true)) {
        $args['sslcertificates'] = $bundle;
    }
    return $args;
}, 10, 2);

/* The hub's link on the product screen */
add_action('add_meta_boxes', function () {
    add_meta_box('artisan-hub', 'OpenPrintHQ', function ($post) {
        $url = get_post_meta($post->ID, '_artisan_hub_url', true);
        $code = get_post_meta($post->ID, '_artisan_hub_model_code', true);
        if ($url) {
            echo '<p>Managed by OpenPrintHQ' . ($code ? ' (' . esc_html($code) . ')' : '') . '.</p>';
            echo '<p>Price, photos, colors and stock come from the hub; edit them there so they stay in sync.</p>';
            echo '<p><a class="button button-primary" target="_blank" href="' . esc_url($url) . '">Open in OpenPrintHQ</a></p>';
        } else {
            echo '<p>Not linked to OpenPrintHQ.</p>';
        }
    }, 'product', 'side', 'high');
});

/* Checkout supply re-check: a second line of defence between a supply change and the next stock push. Fails
 * open if the hub cannot be reached, since WooCommerce's own stock levels still apply. */
function artisan_hub_check_cart() {
    $key = get_option('artisan_hub_api_key');
    if (!$key || !function_exists('WC') || !WC()->cart) {
        return;
    }
    $want = array();
    foreach (WC()->cart->get_cart() as $item) {
        $product = $item['data'];
        if (!$product) {
            continue;
        }
        $sku = $product->get_sku();
        if ($sku) {
            $want[$sku] = ($want[$sku] ?? 0) + (int) $item['quantity'];
        }
    }
    if (!$want) {
        return;
    }
    $resp = wp_safe_remote_get(ARTISAN_HUB_API . '/api/v1/availability?sku=' . rawurlencode(implode(',', array_keys($want)))
        . '&qty=' . rawurlencode(implode(',', array_values($want))), array(
        'timeout' => 4,
        'headers' => array('Authorization' => 'Bearer ' . $key),
    ));
    if (is_wp_error($resp) || wp_remote_retrieve_response_code($resp) !== 200) {
        return;
    }
    $data = json_decode(wp_remote_retrieve_body($resp), true);
    if (!is_array($data) || empty($data['items'])) {
        return;
    }
    foreach ($want as $sku => $qty) {
        if (!array_key_exists($sku, $data['items']) || $data['items'][$sku] === null) {
            continue;
        }
        $can = (int) $data['items'][$sku];
        if ($qty > $can) {
            wc_add_notice(sprintf(
                'Sorry, we can only make %d more of "%s" right now. Please lower the quantity.',
                max(0, $can),
                esc_html($data['names'][$sku] ?? $sku)
            ), 'error');
        }
    }
}
add_action('woocommerce_check_cart_items', 'artisan_hub_check_cart');
add_action('woocommerce_after_checkout_validation', function () {
    artisan_hub_check_cart();
}, 20);

/* When the hub deletes a product it manages, also delete the photos it sideloaded for it, unless another
 * product still uses them. */
function artisan_hub_media_in_use($attachment_id, $exclude_ids) {
    global $wpdb;
    $exclude = implode(',', array_map('intval', $exclude_ids));
    $thumb = (int) $wpdb->get_var($wpdb->prepare(
        "SELECT COUNT(*) FROM {$wpdb->postmeta} WHERE meta_key = '_thumbnail_id' AND meta_value = %s AND post_id NOT IN ($exclude)",
        (string) $attachment_id
    ));
    if ($thumb > 0) {
        return true;
    }
    $like = '%' . $wpdb->esc_like((string) $attachment_id) . '%';
    $rows = $wpdb->get_col($wpdb->prepare(
        "SELECT meta_value FROM {$wpdb->postmeta} WHERE meta_key = '_product_image_gallery' AND meta_value LIKE %s AND post_id NOT IN ($exclude)",
        $like
    ));
    foreach ($rows as $v) {
        if (in_array((string) $attachment_id, explode(',', $v), true)) {
            return true;
        }
    }
    return false;
}

add_action('before_delete_post', function ($post_id) {
    if (get_post_type($post_id) !== 'product' || !get_post_meta($post_id, '_artisan_hub_url', true)) {
        return;
    }
    $ids = array();
    $owners = array((int) $post_id);
    $thumb = (int) get_post_thumbnail_id($post_id);
    if ($thumb) {
        $ids[] = $thumb;
    }
    $gallery = get_post_meta($post_id, '_product_image_gallery', true);
    if ($gallery) {
        $ids = array_merge($ids, array_map('intval', explode(',', $gallery)));
    }
    foreach (get_children(array('post_parent' => $post_id, 'post_type' => 'product_variation', 'fields' => 'ids')) as $vid) {
        $owners[] = (int) $vid;
        $vt = (int) get_post_thumbnail_id($vid);
        if ($vt) {
            $ids[] = $vt;
        }
    }
    foreach (get_attached_media('image', $post_id) as $att) {
        $ids[] = (int) $att->ID;
    }
    $ids = array_unique(array_filter($ids));
    add_action('deleted_post', function ($deleted) use ($post_id, $ids, $owners) {
        if ((int) $deleted !== (int) $post_id) {
            return;
        }
        foreach ($ids as $aid) {
            if (get_post_type($aid) === 'attachment' && !artisan_hub_media_in_use($aid, $owners)) {
                wp_delete_attachment($aid, true);
            }
        }
    });
}, 10, 1);
