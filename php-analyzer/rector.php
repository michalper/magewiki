<?php

declare(strict_types=1);

use Rector\Config\RectorConfig;

// The module path passed at analysis time may contain its own nested
// vendor/ (composer-installed dependencies, tens of thousands of
// files) — never analyze those, only the module's own source. Test/ is
// excluded too: PHPUnit test code is a different quality concern than
// the production code this check is meant to flag.
//
// Anchored to the module (set by run_rector() in public/index.php): a bare
// '*/vendor/*' also matches a module that itself lives in a store's vendor/,
// so every module installed by Composer was skipped as a whole.
$modulePattern = getenv('ANALYZED_MODULE_PATTERN');

return RectorConfig::configure()
    ->withPhpSets(php81: true)
    ->withSkip([$modulePattern . '/vendor/*', $modulePattern . '/Test/*']);
