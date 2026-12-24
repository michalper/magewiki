/**
 * A store's path without the folders all given stores share, e.g. "a/magento" and
 * "b/magento" for /srv/a/magento and /srv/b/magento. The whole path if it's the only one.
 */
export function storeLabel(root: string, roots: string[]): string {
  const parts = root.split("/");
  const others = roots.filter((r) => r !== root).map((r) => r.split("/"));
  if (others.length === 0) return root;
  let shared = 0;
  while (shared < parts.length - 1 && others.every((o) => o[shared] === parts[shared])) shared += 1;
  return parts.slice(shared).join("/");
}
