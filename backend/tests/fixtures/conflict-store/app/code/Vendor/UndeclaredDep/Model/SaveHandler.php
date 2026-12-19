<?php
namespace Vendor\UndeclaredDep\Model;

use Vendor\ConflictA\Plugin\SavePlugin;

class SaveHandler
{
    public function __construct(private readonly SavePlugin $savePlugin)
    {
    }
}
