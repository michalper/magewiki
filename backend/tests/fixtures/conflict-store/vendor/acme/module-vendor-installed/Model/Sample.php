<?php

namespace Acme\VendorInstalled\Model;

/**
 * One finding each for PHPStan (undefined method) and Rector (a property that
 * can use constructor promotion), the two tools that once skipped every module
 * under vendor/.
 */
class Sample
{
    /**
     * @var \stdClass
     */
    private $data;

    public function __construct(\stdClass $data)
    {
        $this->data = $data;
    }

    public function getData(): \stdClass
    {
        return $this->missingMethod($this->data);
    }
}
