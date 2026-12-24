from pathlib import Path

from app.scanner.dto import DiPluginEntry, DiPreferenceEntry, DiVirtualTypeEntry, DiXmlResult
from app.scanner.xml_parse_utils import class_attribute, parse_xml_root

# The areas Magento loads an etc/<area>/ folder for, on top of etc/ itself.
CONFIG_AREAS = ("frontend", "adminhtml", "crontab", "webapi_rest", "webapi_soap", "graphql")


def parse_module_di(etc: Path) -> DiXmlResult:
    """etc/di.xml plus every area's own di.xml, which holds about half of the
    plugins in Magento's core modules."""
    result = parse_di_xml(etc / "di.xml")
    for area in CONFIG_AREAS:
        in_area = parse_di_xml(etc / area / "di.xml", area)
        result.preferences += in_area.preferences
        result.plugins += in_area.plugins
        result.virtual_types += in_area.virtual_types
    return result


def parse_di_xml(path: Path, area: str = "global") -> DiXmlResult:
    root = parse_xml_root(path)
    if root is None:
        return DiXmlResult()

    preferences = [
        DiPreferenceEntry(for_type=for_type, preference_type=preference_type, area=area)
        for el in root.findall("preference")
        if (for_type := class_attribute(el, "for")) and (preference_type := class_attribute(el, "type"))
    ]

    # <virtualType name="X" type="Y"> composes a new "class" from an existing
    # one with different constructor arguments — a very common pattern (UI
    # Component data providers, collections with preset filters) that was
    # previously invisible: only <preference>/<plugin> were parsed from this
    # same file.
    virtual_types = [
        DiVirtualTypeEntry(name=name, virtual_type=virtual_type, area=area)
        for el in root.findall("virtualType")
        if (name := class_attribute(el, "name")) and (virtual_type := class_attribute(el, "type"))
    ]

    plugins: list[DiPluginEntry] = []
    disabled_plugins: list[tuple[str, str, str]] = []
    for type_el in root.findall(".//type"):
        intercepted_type = class_attribute(type_el, "name")
        if not intercepted_type:
            continue
        for plugin_el in type_el.findall("plugin"):
            plugin_name = plugin_el.get("name")
            plugin_class = class_attribute(plugin_el, "type")
            disabled = plugin_el.get("disabled") == "true"
            if plugin_name and disabled:
                disabled_plugins.append((intercepted_type, plugin_name, area))
            if not plugin_name or not plugin_class:
                continue
            sort_order_raw = plugin_el.get("sortOrder")
            plugins.append(
                DiPluginEntry(
                    intercepted_type=intercepted_type,
                    plugin_name=plugin_name,
                    plugin_class=plugin_class,
                    sort_order=int(sort_order_raw) if sort_order_raw else None,
                    disabled=disabled,
                    area=area,
                )
            )

    return DiXmlResult(
        preferences=preferences, plugins=plugins, disabled_plugins=disabled_plugins, virtual_types=virtual_types
    )
