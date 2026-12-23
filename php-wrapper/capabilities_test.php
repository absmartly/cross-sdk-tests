<?php

// Capability test: GET /capabilities reports every self-test result as it is.

declare(strict_types=1);

// Runs in the image build: starts the wrapper's own server.php and checks that GET /capabilities reports each
// self-test's result as it is.
require __DIR__ . '/server.php';

const PROBES = [
    'holdouts' => [HoldoutSelfTest::class, 'holdouts'],
    'holdout_arms' => [HoldoutSelfTest::class, 'holdoutArms'],
    'sharedVariableKeys' => [SharedVariableKeysSelfTest::class, 'result'],
    'switchback' => [SwitchbackSelfTest::class, 'result'],
    'integralFloatAttributes' => [SwitchbackSelfTest::class, 'result'],
];

function checkReported(array $remaining): void
{
    if ($remaining === []) {
        echo "PHP /capabilities: every self-test result is reported as it is\n";
        exit(0);
    }
    $failing = PROBES[array_shift($remaining)] ?? null;
    foreach (PROBES as [$class, $cache]) {
        $property = new ReflectionProperty($class, $cache);
        $property->setValue(null, [$class, $cache] !== $failing);
    }
    (new React\Http\Browser())->get('http://127.0.0.1:3000/capabilities')->then(
        function ($response) use ($failing, $remaining): void {
            $reported = json_decode((string) $response->getBody(), true);
            foreach (PROBES as $capability => $probe) {
                if (($reported[$capability] ?? null) !== ($probe !== $failing)) {
                    throw new RuntimeException("$capability is misreported while " . json_encode($failing) . ' fails');
                }
            }
            checkReported($remaining);
        }
    )->then(null, function (Throwable $e): void {
        fwrite(STDERR, $e->getMessage() . "\n");
        exit(1);
    });
}

checkReported(['none', ...array_keys(PROBES)]);
