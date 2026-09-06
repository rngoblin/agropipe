# Реестр схем artifacts

<table>
  <thead>
    <tr>
      <th>Artifact</th>
      <th>Schema</th>
      <th>Producer</th>
      <th>Consumers</th>
      <th>Semantic validator</th>
    </tr>
  </thead>
  <tbody>
    <tr>
      <td><code>extraction.json</code></td>
      <td><code>ExtractionV2</code>, <code>agro.extraction/v2.0</code></td>
      <td>Первый pass по <code>EXTRACTION_2.0.md</code></td>
      <td>geo, score, cropcalc, reasoning, build, outbound</td>
      <td><code>extraction/CHECK_EXTRACTION.py</code></td>
    </tr>
    <tr>
      <td><code>geo.json</code></td>
      <td><code>GeoV1</code>, <code>agro.geo/v1.0</code> и <code>SurveyTimingV1</code></td>
      <td><code>geo.py</code></td>
      <td>weather, score, cropcalc, build</td>
      <td><code>SurveyTimingV1</code> и <code>CHECK_CROPCALC.py</code></td>
    </tr>
    <tr>
      <td><code>weather.json</code></td>
      <td><code>WeatherV1</code>, <code>agro.weather/v1.0</code></td>
      <td><code>weather.py</code></td>
      <td>weather cache, cropcalc, outbound</td>
      <td>Completeness envelope в <code>WeatherV1</code></td>
    </tr>
    <tr>
      <td><code>cropcalc.json</code></td>
      <td><code>CropcalcV1</code>, <code>agro.cropcalc/v1.0</code></td>
      <td><code>CROPCALC.py</code></td>
      <td>reasoning pass, reasoning checker, outbound</td>
      <td><code>CHECK_CROPCALC.py</code></td>
    </tr>
    <tr>
      <td><code>score.json</code></td>
      <td><code>ScoreV1</code>, <code>agro.score/v1.0</code></td>
      <td><code>reasoning/SCORE.py</code></td>
      <td>reasoning pass, reasoning checker, build</td>
      <td>Deterministic producer и <code>SurveyTimingV1</code></td>
    </tr>
    <tr>
      <td><code>reasoning.json</code></td>
      <td><code>ReasoningV2</code>, <code>agro.reasoning/v2.0</code></td>
      <td>Второй pass по <code>REASONING_2.0.md</code></td>
      <td>reasoning checker, build, i18n</td>
      <td><code>reasoning/CHECK_REASONING.py</code></td>
    </tr>
    <tr>
      <td><code>case.json</code></td>
      <td><code>template.case_schema.Case</code>, <code>meta.version 0.1</code></td>
      <td><code>build_case.py</code></td>
      <td>renderer, dashboard, outcome snapshot</td>
      <td>Authoritative Case model и artifact render checks</td>
    </tr>
    <tr>
      <td>Outbound package</td>
      <td><code>OutboundV1</code>, <code>agro.outbound/v1.0</code></td>
      <td><code>outbound.build_package()</code></td>
      <td>Будущий transport, сейчас privacy suite</td>
      <td><code>CHECK_outbound.py</code></td>
    </tr>
    <tr>
      <td><code>outcome.json</code></td>
      <td><code>template.case_schema.Outcome</code>, <code>agro.outcome/v1.0</code></td>
      <td><code>intake.finalize_outcome()</code></td>
      <td>bot, dashboard</td>
      <td>Outcome model до записи и после чтения</td>
    </tr>
  </tbody>
</table>

Models и loaders находятся в `artifact_contracts.py`. Loader возвращает dict
только после JSON parse, version check и Pydantic validation. Это сохраняет
текущие domain function signatures и не требует большого refactor.

## Ключевые policies по artifacts

* Extraction: current root sections required; `counts`, deprecated
  `media_meta` и pre-harvest legacy branch имеют точечную compatibility.
  Unknown extra forbidden.
* Geo: coordinate envelope и единственный canonical `SurveyTimingV1`.
  Resolved и claimed dates являются разными fields.
* Weather: coordinates, date range, daily sources, completeness и cache
  metadata required. Daily null temperatures не разрешены.
* Cropcalc: yield и vegetation required, numeric result разрешён только в
  соответствующем calculated status.
* Score: factor rows, band, cap metadata, applicability timing и deterministic
  provenance находятся в одном versioned envelope.
* Reasoning: hypotheses, probabilities, evidence refs, recommendations,
  limitations, safety branches и cropcalc-derived sections имеют nested
  models. Probability sum и cross-artifact truth остаются semantic checks.
* Outbound: все whitelisted input facts nullable, photos всегда list,
  weather/cropcalc/counts optional. Survey date названа
  `date_survey_claimed`; canonical value имеет отдельные resolved fields.
* Outcome: writer валидирует before write, loader валидирует before dashboard.
* Case: authoritative schema и renderer semantics не изменены.
