<?php
/**
 * Plugin Name: OpenPrintHQ mail
 * Description: Sends this store's email through the service chosen in the OpenPrintHQ installer (V2-MAIL-04).
 * The settings come from the container's environment, so nothing is stored in WordPress and no SMTP plugin
 * is needed. Without them, WordPress sends the way it always has.
 * License: GPL-2.0-or-later
 * License URI: https://www.gnu.org/licenses/old-licenses/gpl-2.0.html
 */

if (!defined('ABSPATH')) {
    exit;
}

if (getenv('AHI_SMTP_HOST')) {
    add_action('phpmailer_init', function ($phpmailer) {
        $phpmailer->isSMTP();
        $phpmailer->Host = getenv('AHI_SMTP_HOST');
        $phpmailer->Port = (int) (getenv('AHI_SMTP_PORT') ?: 587);
        $phpmailer->SMTPSecure = 'tls';
        $phpmailer->SMTPAutoTLS = true;
        $user = getenv('AHI_SMTP_USER');
        if ($user) {
            $phpmailer->SMTPAuth = true;
            $phpmailer->Username = $user;
            $phpmailer->Password = (string) getenv('AHI_SMTP_PASSWORD');
        }
    });
    $from = getenv('AHI_SMTP_FROM');
    if ($from) {
        add_filter('wp_mail_from', function () use ($from) {
            return $from;
        });
        $name = getenv('AHI_SMTP_FROM_NAME');
        if ($name) {
            add_filter('wp_mail_from_name', function () use ($name) {
                return $name;
            });
        }
    }
}
