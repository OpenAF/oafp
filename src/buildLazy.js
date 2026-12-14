// Only the distribution defers these sections. Source and dev keep ordinary local functions.
// Compile at build time with explicit dependencies so Closure can rename locals independently.
exports.build = function(path) {
   var source = io.readFileString(path + "/oafp.source.js")
   var input = io.createTempFile("oafp-build-", ".js")
   var output = io.createTempFile("oafp-min-", ".js")
   var factories = []
   function minify(code) {
      io.writeFileString(input, code)
      io.writeFileString(output, "")
      var result = $sh([getOpenAFPath() + "opack", "exec", "GoogleCompiler",
         "--language_out", "ECMASCRIPT_2019", "--env", "CUSTOM", "--strict_mode_input", "false",
         "--rewrite_polyfills", "false", "--js", input, "--js_output_file", output]).prefix("compiler").get(0)
      var compiled = io.readFileString(output)
      if (result.exitcode != 0 || !compiled.trim()) throw new Error("Could not compile oafp")
      return compiled
   }
   function defer(name, dependencies, methods) {
      var begin = "// BEGIN deferred " + name, end = "// END deferred " + name
      var start = source.indexOf(begin), stop = source.indexOf(end)
      if (start < 0 || stop <= start || start != source.lastIndexOf(begin) || stop != source.lastIndexOf(end))
         throw new Error("Invalid deferred section: " + name)
      var body = source.substring(start + begin.length, stop)
      var members = methods.map(key => JSON.stringify(key) + ":" + key).join(",")
      var compiled = minify("function create(" + dependencies + ") {\n" + body + "\nreturn {" + members + "}\n}")
      // The only executable string is a fixed build artifact. Never interpolate runtime data.
      var literal = JSON.stringify(compiled + "\nreturn create")
      factories.push(`var ${name}Factory
         const load_${name} = () => ${name}Factory || (${name}Factory = new Function(${literal})())`)
      // params may be replaced between loop passes. Keep mutable state (e.g. counter history)
      // outside the cached factory and refresh the bindings when that happens.
      var bindings = `var ${name}API, ${name}Params
         const get_${name} = () => {
            if (!${name}API || ${name}Params !== params) {
               ${name}API = load_${name}()(${dependencies})
               ${name}Params = params
            }
            return ${name}API
         }
`
      var delegates = methods.map(key =>
         `const ${key} = function() { return get_${name}().${key}.apply(null, arguments) }`
      )
      source = source.slice(0, start) + bindings + delegates.join("\n") + source.slice(stop + end.length)
   }
   try {
      defer("legacyCodecs", "", ["_legacyCodecs"])
      defer("javaGC", "", ["_javaGCParser", "_javaGCFramer"])
      defer("explorer", "params", ["_idesc"])
      defer("diagnostics", "params,_fromJSSLON,_javaPrevious", [
         "_javaOptions", "_javaAPI", "_javaCommand", "_javaCollect", "_javaStacks", "_javaOOM",
         "_javaReport", "_javaMarkdown", "_javaBundle", "_counterDelta", "_javaHPROF"
      ])
      var marker = "// Build inserts shared, stateless factories here."
      if (source.indexOf(marker) < 0) throw new Error("Missing deferred factory insertion point")
      io.writeFileString(path + "/oafp.js", minify(source.replace(marker, () => factories.join("\n"))))
   } finally {
      io.rm(input)
      io.rm(output)
   }
}
