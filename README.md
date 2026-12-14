# OpenAF processor

Takes an input, usually a data structure such as json, and transforms it to an equivalent data structure in another format or visualization. The output data can be filtered through JMESPath, SQL or OpenAF's nLinq and provided transformers can also be applied to it.

## Installing

```bash
opack install oafproc
```

After install you can check more by executing:

```bash
oafp -h
oafp help=filters
oafp help=template
```

> The 'oafp' command is usually installed in the OpenAF main folder.

## Building

On the source folder (/src) using build.yaml oJob:

| Op | Description |
|----|-------------|
| build | Builds 'src/oafp.source.js' and compiles it into 'src/oafp.js'  |
| pack | Builds, tests and creates the 'pack/' folder ready for packing into an oPack |
| clean | Cleans all created artifacts and folders |
| test | Builds and tests |
| dev | Builds a 'src/oafp.source.js' that will dynamically load 'src/include/*' for dev proposes |

### Measuring startup

From `src/`, save the original build before making changes, then rebuild and compare. Each run starts a new OpenAF process. The benchmark alternates the builds and reports median and p95 times to first output and completion and whether output hashes match.

```bash
baseline=$(mktemp -d)
ojob build.yaml op=build
cp oafp.js "$baseline/oafp.js"
ojob ojobs/buildStaticOAFP.yaml path=. output="$baseline/standalone.js"

# After making changes
ojob build.yaml op=build
python3 tests/benchmark.py --no-libs --latency-only --repeat 10 --baseline "$baseline/oafp.js"
ojob ojobs/buildStaticOAFP.yaml path=. output="$baseline/current.js"
python3 tests/benchmark.py --no-libs --latency-only --repeat 10 --archive \
  --baseline "$baseline/standalone.js" --script "$baseline/current.js"
```

`--no-libs` removes `OAFP_LIBS` and all of `OAF_FLAGS` from child processes, including `OAFP.libs`. The archive test uses the bundled CLI's `load("...::js/oafp.js")` mechanism from a temporary directory, away from the checkout's help files.

To measure the actual bundled processor, pass the rebuilt OpenAF JAR and a saved baseline JAR. The temporary archive test above always uses source. Only the running JAR's own `js/oafp.js` can use its bundled classes.

```bash
python3 tests/benchmark.py --no-libs --latency-only --repeat 10 \
  --jar ../../openaf/openaf.jar --baseline /path/to/previous/openaf.jar
```

The build minifies JavaScript. OpenAF can also cache compiled classes for a local script using `loadCompiled()`. To verify reuse on a runtime with a JAR-based cache, run the following from `src/`.

```bash
python3 tests/benchmark.py --no-libs --latency-only --precompile --case tiny-json --repeat 10
```

This uses a temporary copy and reports the initial compilation separately. Direct `oaf -f` and archive loads bypass that disk cache. In a long-running OpenAF script, call `loadOAFP()` once and reuse `oafp(params)` for subsequent requests.

## Examples

```bash
# simple processing through pipe
cat someJsonFile.json | oafp

# simple processing through pipe with scrolling
cat someJsonFile.json | oafp output=ctree | less -r

# specifying the input type and output format
cat data.ndjson | oafp input=ndjson output=cslon
```

```bash
# markdown parsing of a file
oafp file=someFile.md input=md

# table with the latest news from Google
curl -L https://blog.google/rss | oafp path="rss.channel.item" sql="select title, pubDate" output=ctable

# table with the number of people in space per space craft
curl http://api.open-notify.org/astros.json | oafp path="people" sql="select \"craft\", count(1) \"people\" group by \"craft\"" output=ctable

# markdown table with the current closest asteroids to earth
curl "https://api.nasa.gov/neo/rest/v1/feed?API_KEY=DEMO_KEY" | oafp path="near_earth_objects" maptoarray=true output=json | oafp path="[0][].{name:name,magnitude:absolute_magnitude_h,hazardous:is_potentially_hazardous_asteroid,distance:close_approach_data[0].miss_distance.kilometers}" sql="select * order by distance" output=mdtable
```

## See more

Check the main [usage documentation](src/docs/USAGE.md).

Additional documentation:

* [Agent skills](skills/README.md)
* [JSON Schema](src/docs/JSON-SCHEMA.md)
* [Filters](src/docs/FILTERS.md)
* [Template](src/docs/TEMPLATE.md)
* [Examples](src/docs/EXAMPLES.md)
