<?php

declare(strict_types=1);

// Internal-only HTTP wrapper around PHPStan/PHPMD/phpcs/Rector — never
// reachable outside the docker network, called only by the trusted Python
// backend. Still validates module_path and uses array-form proc_open()
// (which execve()s directly, no shell involved) rather than building a
// shell command string, so there's no injection surface even in principle.

header('Content-Type: application/json');

$requestPath = parse_url($_SERVER['REQUEST_URI'] ?? '/', PHP_URL_PATH);
$rawBody = file_get_contents('php://input');
$body = json_decode($rawBody !== false && $rawBody !== '' ? $rawBody : '{}', true);
$modulePath = is_array($body) ? ($body['module_path'] ?? null) : null;

if (!is_string($modulePath) || $modulePath === '' || !is_dir($modulePath)) {
    http_response_code(400);
    echo json_encode(['error' => 'module_path must be an existing directory']);
    exit;
}

// No further prefix restriction beyond is_dir() above: the container's own
// read-only bind mounts (set in docker-compose.yml/k8s, not here) are
// already the real access boundary — module_path can only ever resolve to
// something that was deliberately mounted into this container, whatever
// its host-side path happens to be (the fixture paths are env-var-driven
// and not knowable as a fixed prefix from inside this script).
$realModulePath = realpath($modulePath);
if ($realModulePath === false) {
    http_response_code(400);
    echo json_encode(['error' => 'module_path could not be resolved']);
    exit;
}

// Only phpstan uses this (bitexpert/phpstan-magento's magentoRoot) — optional,
// and falls back to the module's own path (correct for a self-contained
// standalone checkout that ships its own full vendor/magento/*, e.g. the real
// Ordo_Automation fixture) when the caller doesn't know a wider store root.
$magentoRootRaw = is_array($body) ? ($body['magento_root'] ?? null) : null;
$magentoRoot = is_string($magentoRootRaw) && $magentoRootRaw !== '' && is_dir($magentoRootRaw)
    ? (realpath($magentoRootRaw) ?: $realModulePath)
    : $realModulePath;

// Validated against a strict allowlist (not passed straight through) even
// though this endpoint is internal-only — it still ends up as the first
// element of a proc_open() command array, i.e. the actual binary executed.
// Picked by the Python caller from the scanned module's own composer.json
// php constraint (see app/scanner/php_analyzer_client.py's _pick_php_binary);
// php83/php84/php85 are installed side by side for exactly this (see
// Dockerfile) — a scanned module's own vendor/autoload.php, loaded for
// bitexpert/phpstan-magento's class resolution, enforces its declared PHP
// version strictly via Composer's generated platform_check.php, and no
// single fixed interpreter version can satisfy every scanned module.
$phpBinaryRaw = is_array($body) ? ($body['php_binary'] ?? null) : null;
$phpBinary = in_array($phpBinaryRaw, ['php83', 'php84', 'php85'], true) ? $phpBinaryRaw : 'php84';

function run_command(array $command, ?string $cwd = null): array
{
    // stderr is dropped, not piped: nobody reads it, and a tool that fills the
    // pipe's 64 KB buffer waits forever.
    $descriptors = [1 => ['pipe', 'w'], 2 => ['file', '/dev/null', 'w']];
    $process = proc_open($command, $descriptors, $pipes, $cwd);
    if (!is_resource($process)) {
        return ['stdout' => '', 'exit_code' => -1];
    }
    $stdout = stream_get_contents($pipes[1]);
    fclose($pipes[1]);
    proc_close($process);
    return ['stdout' => $stdout === false ? '' : $stdout];
}

// A tool that produced no readable report has checked nothing. Raised instead of
// returning an empty list, which the caller could only read as "clean code".
function require_report(mixed $data, string $tool): array
{
    if (!is_array($data)) {
        throw new RuntimeException($tool . ' produced no readable report');
    }
    return $data;
}

// What to hand to a tool: the module's directory, or, when some folder inside can't be
// read, everything around that folder. Every tool gives up on the whole module when it
// meets one. With nothing readable the tool gets the directory and reports the failure.
function analysed_paths(string $modulePath): array
{
    return readable_paths($modulePath) ?: [$modulePath];
}

function readable_paths(string $dir): array
{
    $entries = is_executable($dir) ? @scandir($dir) : false;
    if ($entries === false) {
        return [];
    }
    $paths = [];
    $complete = true;
    foreach (array_diff($entries, ['.', '..']) as $entry) {
        $path = $dir . '/' . $entry;
        if (is_dir($path) && !is_link($path)) {
            $below = readable_paths($path);
            $complete = $complete && $below === [$path];
            array_push($paths, ...$below);
        } elseif (str_ends_with($entry, '.php')) {
            $paths[] = $path;
        }
    }
    return $complete ? [$dir] : $paths;
}

// The module's own PHP files, without its nested vendor/ and Test/.
function php_files(string $modulePath): array
{
    $skipped = [$modulePath . '/vendor', $modulePath . '/Test'];
    $tree = new RecursiveCallbackFilterIterator(
        new RecursiveDirectoryIterator($modulePath, FilesystemIterator::SKIP_DOTS),
        fn (SplFileInfo $file): bool => !in_array($file->getPathname(), $skipped, true)
    );
    $files = [];
    // An unreadable folder is left out, see readable_paths().
    $allFiles = new RecursiveIteratorIterator($tree, flags: RecursiveIteratorIterator::CATCH_GET_CHILD);
    foreach ($allFiles as $file) {
        if ($file->isFile() && $file->getExtension() === 'php') {
            $files[] = $file->getPathname();
        }
    }
    return $files;
}

// PHP's default 128M memory_limit is nowhere near enough for a real module
// (confirmed empirically: PHPStan crashed silently — empty stdout, exit 255
// — analysing the real 828-class Ordo_Automation module). Run every tool as
// `php -d memory_limit=-1 <binary>` rather than invoking vendor/bin/* via
// its own shebang, so the override applies uniformly to all four.
function with_memory_limit(string $phpBinary, string $binary): array
{
    return [$phpBinary, '-d', 'memory_limit=-1', $binary];
}

// NEON single-quoted strings escape an embedded ' by doubling it, same as
// YAML — these paths come from realpath() upstream (not arbitrary user
// text), but escape defensively anyway rather than assume that always holds.
function neon_quote(string $value): string
{
    return "'" . str_replace("'", "''", $value) . "'";
}

// PHPStan and Rector match excluded paths with fnmatch(), where "[1]" or "*" in a
// folder's name isn't literal, so the module's own vendor/ and Test/ were analysed.
// "?" stands for any one character; only files of this module are matched anyway.
function glob_path(string $path): string
{
    return str_replace(['[', ']', '*'], '?', $path);
}

// magentoRoot/bootstrapFiles can't be set dynamically via %env(...)% in
// phpstan.neon itself — confirmed empirically that PHPStan's env()
// resolution doesn't reliably apply to these two keys (one left the literal,
// unsubstituted "%env(...)%" text in a file path; the other failed
// differently, as a Nette DI "Statement" object reaching code that expects a
// plain string). Generating a tiny overlay config with both as literal, real
// paths and including the real phpstan.neon from it sidesteps the issue.
// PHPStan's own "PHP version for analysis: X (from runtime)" auto-detection
// (visible in --debug output) does not actually reach every rule — confirmed
// empirically with a minimal reproduction: a bare `private const array X =
// [...]` (valid PHP 8.3+ syntax) still raised the non-ignorable
// classConstant.nativeTypeNotSupported error when run under php85 with
// nothing else in the config, and only setting `phpVersion` explicitly as a
// literal integer fixed it. Maps 1:1 to the three binaries installed in the
// Dockerfile.
const PHP_VERSION_IDS = ['php83' => 80300, 'php84' => 80400, 'php85' => 80500];

// Whether the scanned code comes with Magento itself: installed by Composer, or
// a checkout of the magento2 repository.
function has_real_magento(string $magentoRoot): bool
{
    return is_dir($magentoRoot . '/vendor/magento/framework')
        || is_dir($magentoRoot . '/lib/internal/Magento/Framework');
}

function _run_phpstan_with_bootstrap(
    string $root, string $modulePath, string $magentoRoot, string $autoloadFile, string $phpBinary,
    array $skipFiles = []
): ?array {
    $overlayPath = tempnam(sys_get_temp_dir(), 'phpstan_overlay_') . '.neon';
    $phpVersionId = PHP_VERSION_IDS[$phpBinary] ?? PHP_VERSION_IDS['php84'];
    // The stub's empty stand-ins win over the real classes, so with a real
    // Magento loaded they only hide its methods and constants.
    $needsStub = $autoloadFile === $root . '/noop-autoload.php' || !has_real_magento($magentoRoot);
    file_put_contents(
        $overlayPath,
        "includes:\n    - " . neon_quote($root . '/phpstan.neon') . "\n" .
        "parameters:\n" .
        "    phpVersion: $phpVersionId\n" .
        "    magento:\n        magentoRoot: " . neon_quote($magentoRoot) . "\n" .
        "    bootstrapFiles:\n        - " . neon_quote($autoloadFile) . "\n" .
        ($needsStub ? "    scanFiles:\n        - " . neon_quote($root . '/magento-core.stub') . "\n" : '') .
        // The module's own nested vendor/ and Test/ only, see phpstan.neon.
        // Test/ is Magento's standard test layout: PHPUnit mock chains are a
        // different concern than the production code these findings are about,
        // and made up 10204 of 11788 findings on a real 828-class module.
        "    excludePaths:\n        - " . neon_quote(glob_path($modulePath) . '/vendor/*') . "\n" .
        "        - " . neon_quote(glob_path($modulePath) . '/Test/*') . "\n" .
        implode('', array_map(fn (string $file): string => '        - ' . neon_quote(glob_path($file)) . "\n", $skipFiles))
    );
    try {
        $result = run_command([
            ...with_memory_limit($phpBinary, $root . '/vendor/bin/phpstan'),
            'analyse', '--error-format=json', '--no-progress', '--configuration=' . $overlayPath, ...analysed_paths($modulePath),
        ]);
    } finally {
        unlink($overlayPath);
    }
    $data = json_decode($result['stdout'], true);
    if (!is_array($data)) {
        return null;
    }
    // A non-empty top-level "errors" entry means PHPStan itself crashed
    // (a config/internal error, not a per-file analysis result) — confirmed
    // as a real risk by a separate, battle-tested internal Magento-module
    // scanner: bitexpert/phpstan-magento's autoloader services (Factory/
    // Proxy/ExtensionInterface) can throw this way when magentoRoot isn't
    // backed by a real Magento install. Only treat it as a full failure (to
    // trigger run_phpstan()'s own retry-without-bootstrap below) when
    // "files" is ALSO empty — if PHPStan ever emits both a scan-wide error
    // alongside real per-file messages, those real messages are still worth
    // keeping. Verified directly against this sidecar's own two real cases
    // (a real vendor/autoload.php, and the no-op fallback) that "errors" is
    // normally empty — this is a defensive check for a failure mode not yet
    // observed here, not a fix for one that was.
    if (!empty($data['errors']) && empty($data['files'])) {
        return null;
    }
    return $data;
}

function run_phpstan(string $root, string $modulePath, string $magentoRoot, string $phpBinary): array
{
    // bitexpert's autoloaders only synthesize Magento's *Factory/*Proxy/
    // extension-interface classes (generated code that never exists as real
    // files) — an ordinary real class like Magento\Backend\Block\Template
    // still needs the scanned store's own real Composer autoloader to
    // resolve at all, confirmed empirically: bitexpert's magentoRoot alone
    // left those as "extends unknown class". Falls back to a no-op file when
    // the scanned module has no real vendor/autoload.php of its own (e.g. a
    // minimal fixture) — bootstrapFiles require()s the path unconditionally.
    $realAutoload = $magentoRoot . '/vendor/autoload.php';
    $noopAutoload = $root . '/noop-autoload.php';
    $preferredAutoload = is_file($realAutoload) ? $realAutoload : $noopAutoload;

    $usedAutoload = $preferredAutoload;
    $data = _run_phpstan_with_bootstrap($root, $modulePath, $magentoRoot, $usedAutoload, $phpBinary);
    if ($data === null && $preferredAutoload !== $noopAutoload) {
        // The real autoloader can fail outright — most commonly, the scanned
        // module's own composer.json declares a PHP version requirement this
        // sidecar's own PHP runtime doesn't satisfy (Composer's generated
        // vendor/composer/platform_check.php enforces this strictly, and
        // can't be disabled without mutating the scanned module's own files,
        // which MageWiki never does). Retry without the real autoloader:
        // bitexpert's magentoRoot-independent features (DataObject magic
        // methods, ObjectManager type hints) and the custom stub still apply,
        // just without real-class resolution — degraded, not zero, findings,
        // for a module whose PHP requirement doesn't match this sidecar's.
        $usedAutoload = $noopAutoload;
        $data = _run_phpstan_with_bootstrap($root, $modulePath, $magentoRoot, $usedAutoload, $phpBinary);
    }
    $data = require_report($data, 'phpstan');
    // One file with a syntax error makes PHPStan report that error and nothing
    // about the other files. Analyse those again without it.
    $brokenFiles = array_keys(array_filter(
        $data['files'] ?? [],
        fn (array $info): bool => in_array('phpstan.parse', array_column($info['messages'] ?? [], 'identifier'), true)
    ));
    if ($brokenFiles !== []) {
        // null when no other file is left; the syntax errors are then the whole answer.
        $rest = _run_phpstan_with_bootstrap(
            $root, $modulePath, $magentoRoot, $usedAutoload, $phpBinary, $brokenFiles
        );
        $data['files'] += $rest['files'] ?? [];
    }
    $findings = [];
    foreach (($data['files'] ?? []) as $file => $info) {
        foreach (($info['messages'] ?? []) as $message) {
            $findings[] = ['file' => $file, 'line' => $message['line'] ?? null, 'message' => $message['message'] ?? ''];
        }
    }
    return $findings;
}

function run_phpmd(string $root, string $modulePath, string $phpBinary): array
{
    // Skips the module's own nested vendor/, anchored to the module's path so
    // that a module living in the store's vendor/ isn't skipped itself. The
    // path goes in as is: PHPMD (PDepend's ExcludePathFilter) escapes it on its
    // own, and escaping it here too made it match nothing for any path with a
    // "-" or "." in it. phpcs below doesn't escape, so there it is needed.
    // PHPMD splits both arguments at every comma and has no way to escape one,
    // so it gets paths relative to the module, and "*" for a comma in the pattern.
    $paths = implode(',', array_map(
        fn (string $path): string => '.' . substr($path, strlen($modulePath)),
        analysed_paths($modulePath)
    ));
    $result = run_command([
        ...with_memory_limit($phpBinary, $root . '/vendor/bin/phpmd'), $paths, 'json', 'codesize,unusedcode,design',
        '--exclude', str_replace(',', '*', $modulePath) . '/vendor/*',
    ], $modulePath);
    $data = require_report(json_decode($result['stdout'], true), 'phpmd');
    $findings = [];
    foreach (($data['files'] ?? []) as $fileEntry) {
        $file = $fileEntry['file'] ?? '';
        foreach (($fileEntry['violations'] ?? []) as $violation) {
            $findings[] = [
                'file' => $file,
                'line' => $violation['beginLine'] ?? null,
                'message' => $violation['description'] ?? '',
            ];
        }
    }
    return $findings;
}

function run_phpcs(string $root, string $modulePath, string $phpBinary): array
{
    // phpcs writes deprecation/CSS-sniff-registration noise to stdout ahead
    // of the JSON report itself, which silently corrupts a stdout-based
    // parse (json_decode on the mixed text returns null, and "?? []"
    // swallows that into an empty, wrongly-"clean" result) — write the
    // report to its own file instead.
    $reportFile = tempnam(sys_get_temp_dir(), 'phpcs_');
    // tempnam() returns false (not an exception) if it can't create the file
    // — e.g. a full/unwritable temp dir — which previously reached
    // file_get_contents(false) as an uncaught TypeError, a 500 the Python
    // client already tolerates (fails open to "no phpcs findings"), but
    // worth not crashing on: report it like any other tool failure instead.
    if ($reportFile === false) {
        throw new RuntimeException('phpcs: could not create a report file');
    }
    // A module's own phpcs.xml.dist/phpcs.xml (if it ships one) wins over the
    // bare Magento2 ruleset — confirmed against a real case: a module can
    // deliberately exclude specific rule families as a documented style
    // decision (e.g. typed native PHP signatures instead of exhaustive
    // docblocks), and its own CI respects that; re-flagging those same rules
    // here produced findings the module's own maintainers already decided
    // aren't real problems, not genuine noise in MageWiki's own config this
    // time.
    $ownRuleset = null;
    foreach (['phpcs.xml.dist', 'phpcs.xml'] as $candidate) {
        if (is_file($modulePath . '/' . $candidate)) {
            $ownRuleset = $modulePath . '/' . $candidate;
            break;
        }
    }
    try {
        // Anchored to the real $modulePath, not a bare "*/vendor/*" --
        // phpcs's own CLI --ignore= is *always* matched as an unanchored,
        // case-insensitive substring over the file's full absolute path
        // (Config.php forces type='absolute'; there's no CLI way to get
        // 'relative' matching, only a ruleset XML <exclude-pattern> can).
        // The bare pattern matched any ancestor directory merely *named*
        // "Vendor" case-insensitively -- which, until this fix, silently
        // excluded every module this project has ever scanned under
        // app/code/Vendor/* (its own test/demo fixtures) from phpcs
        // entirely, confirmed empirically against the real sidecar.
        // Magento's own convention always puts a module's Test/ directory
        // directly at its root (same assumption php_analyzer_client.py's
        // own phpstan excludePaths already makes), so the simpler
        // two-pattern anchored form below covers the real case.
        //
        // $modulePath itself is preg_quote()'d (delimiter backtick, matching
        // Filter::shouldIgnorePath()'s own `pattern`i wrap) before the
        // literal /vendor/* and /Test/* suffixes are appended -- phpcs's
        // own strtr() only ever translates a bare "*" into ".*" and "\,"
        // back into ",", so this keeps that translation working for our two
        // intentional wildcards while stopping any regex metacharacter that
        // happens to appear in the real path (e.g. a parenthesis in a
        // directory name) from being interpreted as part of the pattern
        // instead of matched literally. A comma is escaped for phpcs, which
        // otherwise splits the pattern there and then skips every file. A "*" in
        // the path becomes "." (any one character), as phpcs would rewrite it.
        $quotedModulePath = str_replace([',', '\\*'], ['\\,', '.'], preg_quote($modulePath, '`'));
        run_command([
            ...with_memory_limit($phpBinary, $root . '/vendor/bin/phpcs'), '--standard=' . ($ownRuleset ?? 'Magento2'),
            '--report=json', '--report-file=' . $reportFile, '--extensions=php',
            '--ignore=' . $quotedModulePath . '/vendor/*,' . $quotedModulePath . '/Test/*', ...analysed_paths($modulePath),
        ]);
        $data = require_report(json_decode((string) file_get_contents($reportFile), true), 'phpcs');
    } finally {
        unlink($reportFile);
    }
    $findings = [];
    foreach (($data['files'] ?? []) as $file => $info) {
        foreach (($info['messages'] ?? []) as $message) {
            $findings[] = [
                'file' => $file,
                'line' => $message['line'] ?? null,
                'message' => trim(($message['source'] ?? '') . ': ' . ($message['message'] ?? '')),
            ];
        }
    }
    return $findings;
}

function run_rector(string $root, string $modulePath, string $phpBinary): array
{
    // Read by rector.php, which has no other way to learn the module path.
    putenv('ANALYZED_MODULE_PATTERN=' . glob_path($modulePath));
    $result = run_command([
        ...with_memory_limit($phpBinary, $root . '/vendor/bin/rector'), 'process', ...analysed_paths($modulePath), '--dry-run',
        '--output-format=json', '--config=' . $root . '/rector.php', '--no-progress-bar',
    ]);
    $data = require_report(json_decode($result['stdout'], true), 'rector');
    $findings = [];
    foreach (($data['file_diffs'] ?? []) as $diff) {
        $rules = implode(', ', $diff['applied_rectors'] ?? []);
        // Rector reports "file" relative to this process's CWD (/opt/analyzer
        // per the Dockerfile's WORKDIR), not absolute like every other tool
        // here — resolve it so downstream relativization against the module
        // root actually works instead of producing a "../../Users/..." path.
        // realpath() can genuinely fail here (a TOCTOU race: the flagged
        // file deleted/moved between Rector's own dry-run analysis and this
        // call) — fall back to null (no file), not the raw, still-CWD-
        // relative string, which _relativize() on the Python side can't
        // resolve against module_root either and would otherwise persist
        // verbatim as a nonsensical path like "../../module/File.php".
        $rawFile = $diff['file'] ?? '';
        $resolvedFile = realpath($rawFile);
        $findings[] = [
            'file' => $resolvedFile !== false ? $resolvedFile : null,
            'line' => null,
            'message' => 'Rector would apply: ' . ($rules !== '' ? $rules : 'unknown rule'),
        ];
    }
    return $findings;
}

function run_phpmetrics(string $root, string $modulePath, string $phpBinary): array
{
    // --report-violations emits an XML in the same "PMD Violation" shape
    // phpmd itself produces, encoding PhpMetrics' own built-in risk
    // thresholds (complexity, cohesion, Halstead bug prediction, package
    // coupling) directly — confirmed empirically against a real 1514-class
    // module rather than inventing thresholds from the raw --report-json
    // metrics ourselves.
    //
    // It gets a list of files, not the module's directory: in a directory it
    // skips every path that merely contains "test", "cache" or "spec", such as
    // LatestProducts.php. The list goes in a config file because a path given as
    // an argument is split at every comma.
    $reportFile = tempnam(sys_get_temp_dir(), 'phpmetrics_');
    if ($reportFile === false) {
        throw new RuntimeException('phpmetrics: could not create a report file');
    }
    $configFile = $reportFile . '.json';
    try {
        file_put_contents($configFile, json_encode(['includes' => php_files($modulePath)]));
        run_command([
            ...with_memory_limit($phpBinary, $root . '/vendor/bin/phpmetrics'),
            '--config=' . $configFile, '--report-violations=' . $reportFile, '--quiet',
        ]);
        $xml = @simplexml_load_file($reportFile);
    } finally {
        unlink($reportFile);
        unlink($configFile);
    }
    if ($xml === false) {
        throw new RuntimeException('phpmetrics produced no readable report');
    }
    $findings = [];
    foreach ($xml->file as $fileEl) {
        // Confirmed empirically: this is a class/interface FQCN (or, for a
        // package-level rule like "Stable Dependencies Principle", a
        // namespace *prefix* ending in "\\") — never a real file path, unlike
        // every other tool here. The trailing "\\" is deliberately NOT
        // stripped here: it's the only signal the Python client has to tell
        // a package-level prefix apart from a real FQCN before doing its
        // fqcn_to_file lookup. An earlier version stripped it here, which
        // meant a class genuinely named e.g. "Vendor\Module" (a legitimate
        // PSR-4 pattern, a class named after its own namespace segment)
        // could be silently mis-attributed a package-level finding that
        // wasn't really about it.
        $className = (string) $fileEl['name'];
        foreach ($fileEl->violation as $violation) {
            $rule = (string) $violation['rule'];
            $message = trim(preg_replace('/\s+/', ' ', (string) $violation) ?? '');
            $findings[] = ['class' => $className, 'line' => null, 'message' => "$rule: $message"];
        }
    }
    return $findings;
}

// A wall-clock cap on run_phpunit() specifically -- the one tool here that
// actually executes third-party test code rather than only parsing it, so a
// test's own infinite loop or sleep can't hang this sidecar indefinitely.
// `timeout -s KILL` (not the gentler default SIGTERM) since a hung PHP
// process ignoring SIGTERM is exactly the failure mode this exists to catch.
const PHPUNIT_TIMEOUT_SECONDS = 90;

function why_phpunit_stopped(string $output, float $seconds): string
{
    if ($seconds >= PHPUNIT_TIMEOUT_SECONDS) {
        return 'still running after ' . PHPUNIT_TIMEOUT_SECONDS . ' seconds';
    }
    $errors = preg_grep('/\berror\b/i', explode("\n", $output)) ?: ['no error message'];
    return mb_substr(trim(reset($errors)), 0, 500);
}

function run_phpunit(string $modulePath, string $phpBinary): array
{
    // Deliberately the MODULE's own vendor/bin/phpunit + its own
    // phpunit.xml(.dist), never a containing store's dev/tests/unit harness
    // -- confirmed empirically against a real module (Ordo_Automation)
    // nested inside a full store checkout that this does NOT work the other
    // way: the module's own Test/Unit/bootstrap.php resolves its
    // "../../vendor/autoload.php" relative to ITS OWN root, which only
    // exists when the module was composer-installed standalone (its own
    // complete, self-contained checkout), not when nested three levels deep
    // inside a store's vendor/ tree. A module relying only on a containing
    // store's test harness simply doesn't get this check -- not a
    // regression, the same kind of scope limit Ordo's own phpunit.xml.dist
    // already documents for Test/Integration/Test/Api ("bootstrap a real,
    // installed Magento application... see the docker-compose environment").
    $phpunitBinary = $modulePath . '/vendor/bin/phpunit';
    $unitTestDir = $modulePath . '/Test/Unit';
    $ownConfig = null;
    foreach (['phpunit.xml', 'phpunit.xml.dist'] as $candidate) {
        if (is_file($modulePath . '/' . $candidate)) {
            $ownConfig = $modulePath . '/' . $candidate;
            break;
        }
    }
    if (!is_file($phpunitBinary) || !is_dir($unitTestDir) || $ownConfig === null) {
        return ['executed' => false];
    }

    $cacheDir = sys_get_temp_dir() . '/phpunit_cache_' . bin2hex(random_bytes(8));
    $junitFile = tempnam(sys_get_temp_dir(), 'phpunit_junit_');
    $cloverFile = tempnam(sys_get_temp_dir(), 'phpunit_clover_');
    if ($junitFile === false || $cloverFile === false) {
        // tempnam() failing (e.g. a full/unwritable temp dir) -- fail open,
        // same as every other tool here when its own report can't be
        // produced.
        return ['executed' => false];
    }

    // Real sandboxing for the one call in this whole sidecar that executes
    // third-party PHP, not just "it's in a container": disable_functions
    // blocks every shell/process-spawning function a malicious test's
    // setUp()/test body could call (exec/shell_exec/system/passthru/
    // proc_open/popen/pcntl_*) -- verified this doesn't break a real test
    // suite (Ordo_Automation's own 3013 tests still pass with these
    // disabled). memory_limit caps a memory-exhaustion attempt (PHP fatals
    // itself on it rather than the container OOM-killing). The `timeout`
    // wrapper below catches an infinite loop a memory cap wouldn't. Network
    // egress for this whole container is cut off independently at the
    // Docker Compose level (see docker-compose.yml) as a second layer that
    // doesn't depend on this list being complete.
    $disabledFunctions = 'exec,shell_exec,system,passthru,proc_open,popen,pcntl_exec,pcntl_fork,'
        . 'proc_nice,proc_terminate,proc_close';

    try {
        $started = microtime(true);
        $output = run_command([
            'timeout', '-s', 'KILL', '-k', '5', (string) PHPUNIT_TIMEOUT_SECONDS,
            $phpBinary,
            '-d', 'memory_limit=512M',
            '-d', 'display_errors=stdout', // for why_phpunit_stopped()
            '-d', "disable_functions=$disabledFunctions",
            '-d', 'pcov.enabled=1',
            // Must match the module's own phpunit.xml <source><include> base
            // (confirmed empirically: PCOV only attributes coverage to files
            // under this exact directory, and a narrower one than the
            // <source> base silently produced all-zero coverage even though
            // the tests genuinely ran and passed).
            '-d', "pcov.directory=$modulePath",
            $phpunitBinary,
            '--configuration=' . $ownConfig,
            '--do-not-cache-result',
            '--cache-directory=' . $cacheDir,
            '--no-progress',
            '--colors=never',
            '--log-junit=' . $junitFile,
            '--coverage-clover=' . $cloverFile,
            $unitTestDir,
        ])['stdout'];
        $seconds = microtime(true) - $started;

        $junit = is_file($junitFile) ? @simplexml_load_file($junitFile) : false;
        $clover = is_file($cloverFile) ? @simplexml_load_file($cloverFile) : false;
    } finally {
        @unlink($junitFile);
        @unlink($cloverFile);
        // $cacheDir is this function's own generated path (random suffix),
        // never attacker-controlled -- safe to shell out to rm -rf for it
        // specifically, unlike every other command in this file which stays
        // array-form/no-shell on principle.
        if (is_dir($cacheDir)) {
            run_command(['rm', '-rf', $cacheDir]);
        }
    }

    if ($junit === false) {
        // PHPUnit writes its report at the very end, so without one the suite
        // didn't get there. That is a problem to report, not "no tests".
        return ['executed' => true, 'stopped' => why_phpunit_stopped($output, $seconds)];
    }

    // Every individual <testcase>, not the aggregate counts on any one
    // <testsuite> -- JUnit XML nests a per-class <testsuite> inside the
    // top-level one, and summing attributes at the wrong nesting level would
    // double-count. Counting leaf <testcase> elements directly sidesteps the
    // ambiguity entirely regardless of how deep the suite nesting goes.
    //
    // Excludes a <testcase> containing a <skipped/> or <incomplete/> child --
    // PHPUnit emits those without actually running the test body, so
    // counting them in tests_run inflated the reported count relative to
    // tests that genuinely executed (passed or failed), the same way
    // tests_failed already only counts failure/error, not every <testcase>.
    $testcases = $junit->xpath('//testcase[not(skipped) and not(incomplete)]') ?: [];
    $failingCases = $junit->xpath('//testcase[failure or error]') ?: [];
    $failures = [];
    foreach ($failingCases as $testcase) {
        $problem = isset($testcase->failure) ? $testcase->failure : $testcase->error;
        $failures[] = [
            'test' => trim((string) ($testcase['class'] ?? '') . '::' . (string) ($testcase['name'] ?? '')),
            'message' => trim((string) ($problem['message'] ?? (string) $problem)),
        ];
    }

    $coveragePercent = null;
    // <project><metrics> directly (not //metrics) -- Clover XML also has one
    // <metrics> per <file> and per <package>, which would double- (or
    // many-times-over-) count if summed indiscriminately; <project>'s own
    // direct child already is the real aggregate across the whole report.
    if ($clover !== false) {
        $projectMetrics = $clover->project->metrics ?? null;
        if ($projectMetrics !== null) {
            $statements = (int) $projectMetrics['statements'];
            $covered = (int) $projectMetrics['coveredstatements'];
            if ($statements > 0) {
                $coveragePercent = round($covered / $statements * 100, 2);
            }
        }
    }

    return [
        'executed' => true,
        'tests_run' => count($testcases),
        'tests_failed' => count($failingCases),
        'coverage_percent' => $coveragePercent,
        'failures' => $failures,
    ];
}

$analyzerRoot = dirname(__DIR__);

$tools = [
    '/phpstan' => 'run_phpstan',
    '/phpmd' => 'run_phpmd',
    '/phpcs' => 'run_phpcs',
    '/rector' => 'run_rector',
    '/phpmetrics' => 'run_phpmetrics',
];

if (!isset($tools[$requestPath]) && $requestPath !== '/phpunit') {
    http_response_code(404);
    echo json_encode(['error' => 'unknown tool: ' . $requestPath]);
    exit;
}

try {
    if ($requestPath === '/phpunit') {
        echo json_encode(run_phpunit($realModulePath, $phpBinary));
        exit;
    }
    // PHPStan treats "no files" as an error like any other.
    if (php_files($realModulePath) === []) {
        echo json_encode(['findings' => []]);
        exit;
    }
    $findings = $requestPath === '/phpstan'
        ? run_phpstan($analyzerRoot, $realModulePath, $magentoRoot, $phpBinary)
        : ($tools[$requestPath])($analyzerRoot, $realModulePath, $phpBinary);
} catch (Throwable $e) {
    // An uncaught exception/fatal error here previously reached PHP's
    // built-in dev server's own handler, which closes the connection with a
    // 200 and an empty body rather than a proper 500 — the Python client's
    // raise_for_status() doesn't catch that (200 isn't an error status), so
    // it went on to fail parsing an empty body as JSON. Confirmed in
    // production: that propagated all the way up and failed persisting the
    // *whole module*, not just "no findings from this one tool" the way
    // every other failure mode here is designed to degrade. A real 500 with
    // a JSON body is both correctly caught by the Python client already
    // (fails open per tool) and gives something useful in logs instead of a
    // silent empty response.
    http_response_code(500);
    echo json_encode(['error' => $e->getMessage()]);
    exit;
}
echo json_encode(['findings' => $findings]);
