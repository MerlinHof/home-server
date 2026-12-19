<?php
declare(strict_types=1);
if (($_GET['api'] ?? '') === 'health') {
    header('Content-Type: application/json; charset=utf-8');
    echo json_encode(['ok' => true, 'site' => '{{DOMAIN}}', 'php' => PHP_VERSION]); exit;
}
$file = __DIR__ . '/visits.txt';
$visits = (int) (@file_get_contents($file) ?: 0) + 1;
@file_put_contents($file, (string) $visits, LOCK_EX);
?>
<!doctype html><html lang="en"><head><meta charset="utf-8"><meta name="viewport" content="width=device-width,initial-scale=1">
<title>{{DOMAIN}}</title><link rel="stylesheet" href="/assets/style.css"></head><body><main>
<span>PHP backend starter</span><h1>{{DOMAIN}}</h1>
<p>PHP <?= htmlspecialchars(PHP_VERSION, ENT_QUOTES, 'UTF-8') ?> is running behind Caddy and PHP-FPM.</p>
<div><b><?= $visits ?></b><small>requests recorded by PHP in this website</small></div>
<a href="/?api=health">Open the example JSON endpoint →</a></main></body></html>
