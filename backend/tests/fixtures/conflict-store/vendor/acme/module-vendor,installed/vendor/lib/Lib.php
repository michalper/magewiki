<?php

namespace Lib;

/**
 * A third-party library a module ships in its own vendor/. PHPMD would report
 * the unused private method if that folder weren't skipped.
 */
class Lib
{
    private function unused(): void
    {
    }
}
