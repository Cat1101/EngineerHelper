// djvujs-dist 0.5.4 publishes extensionless imports for bundlers.
export function resolve(name, context, next) {
  const internal = context.parentURL?.includes("/djvujs-dist/");
  if (internal && (name.startsWith(".") || name === "pngjs/browser") && !name.endsWith(".js")) {
    return next(name + ".js", context);
  }
  return next(name, context);
}
