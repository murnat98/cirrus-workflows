"""Cirrus ports of Google's official Workflows samples.

Each program below is written in Cirrus; the test compiles it and asserts the
result is *identical* (modulo whitespace inside ${...}) to the YAML published
in github.com/GoogleCloudPlatform/workflows-samples. `step name { }` blocks
are used so the generated step names match the sample's names.
"""
import pytest
import yaml

from conftest import TESTS, compile_data, normalize

CASES = {
    "expression": '''
step get_message {
    name = "Harsha"
    last_name = "Kapoor"
    full_name = name + " " + last_name
    temperature_C = 27
    temperature_F = temperature_C * 9/5 + 32
    temperature_msg = "Current temperature is " + string(temperature_F) + " F"
}
step return_value { return temperature_msg }
''',

    "iterate_for_range": '''
step assignStep { sum = 0 }
step loopStep {
    for v in 1..9 {
        step sumStep { sum = sum + v }
    }
}
step returnStep { return sum }
''',

    "iterate_map": '''
step assignStep {
    map = {1: 10, 2: 20, 3: 30}
    sum = 0
}
step loopStep {
    for key in keys(map) {
        step sumStep { sum = sum + map[key] }
    }
}
step returnStep { return sum }
''',

    "loop_scope": '''
step init { workflowScope = "foo" }
step outerLoop {
    for outerLoopValue in [1, 2, 3, 4] {
        step outerLoopAssign { outerLoopScope = workflowScope }
        step innerLoop {
            for innerLoopValue in [5, 6, 7, 8] {
                step innerLoopAssign {
                    workflowScope = innerLoopValue
                    innerLoopScope = outerLoopScope
                }
            }
        }
    }
}
step final { return [workflowScope] }
''',

    "parallel_shared_variables": '''
step assignStep {
    input = ["apples", "oranges"]
    my_result = {}
}
step parallelStep {
    parallel {
        branch getStock {
            step callGetStock { local_result = http.get("http://mystore.com/getStock/" + input[0]) }
            step assignResult1 {
                my_result["getStock"] = local_result.body.some.entry
                temp = 1
                temp2 = "foo"
            }
        }
        branch orderStock {
            step callOrderStock { local_result = http.get("http://mystore.com/orderStock/" + input[1]) }
            step assignResult2 {
                my_result["orderStock"] = local_result.body.some.entry
                temp = 2
            }
        }
    }
}
''',

    "parallel_branch": '''
workflow main(args) {
    step init {
        user = {}
        notification = {}
    }
    step parallelStep {
        parallel {
            branch getUser {
                step getUserCall { user = http.get("https://example.com/users/" + args.userId) }
            }
            branch getNotification {
                step getNotificationCall {
                    notification = http.get("https://example.com/notification/" + args.notificationId)
                }
            }
        }
    }
}
''',

    "parallel_aggregate": '''
workflow main(input) {
    step init {
        numWords = 0
        corpuses = ["sonnets", "various", "1kinghenryvi", "2kinghenryvi", "3kinghenryvi",
                    "comedyoferrors", "kingrichardiii", "titusandronicus", "tamingoftheshrew",
                    "loveslabourslost"]
    }
    step runQueries {
        parallel for corpus in corpuses {
            step runQuery {
                query = googleapis.bigquery.v2.jobs.query(
                    projectId: sys.get_env("GOOGLE_CLOUD_PROJECT_ID"),
                    body: {
                        useLegacySql: false,
                        query: "SELECT COUNT(DISTINCT word) FROM `bigquery-public-data.samples.shakespeare` " + " WHERE corpus='" + corpus + "' ",
                    },
                )
            }
            step add { numWords = numWords + int(query.rows[0].f[0].v) }
        }
    }
    step done { return numWords }
}
''',

    "parallel_inline": '''
workflow main(args) {
    step init {
        workflow_id = "translate"
        texts_to_translate = [
            {text: "hello world!", source: "en", target: "fr"},
            {text: "你好 世界！", source: "zh-CN", target: "en"},
            {text: "No hablo español!", source: "es", target: "en"},
        ]
        translated = ["", "", ""]
    }
    step parallel_translate {
        parallel for i in 0..len(texts_to_translate) - 1 {
            step basic_translate {
                r = googleapis.translate.v2.translations.translate(
                    body: {q: args.text, target: args.target, format: "text", source: args.source})
            }
            step set_result { translated[i] = r }
        }
    }
    step return { return translated }
}
''',

    "error_retry_custom": '''
step read_item {
    try {
        api_response = http.get("https://example.com/someapi")
    } retry(predicate: http.default_retry_predicate, max_retries: 5,
            backoff: {initial_delay: 2, max_delay: 60, multiplier: 2})
}
''',

    "error_retry_predicate": '''
workflow main() {
    step read_item {
        try {
            api_response = http.get("https://example.com/someapi")
        }
        retry(predicate: my_own_predicate, max_retries: 5,
              backoff: {initial_delay: 2, max_delay: 60, multiplier: 2})
    }
    step last_step { return "OK" }
}

workflow my_own_predicate(e) {
    step log_error_tags { sys.log(e.tags, "INFO") }
    step log_error_message { sys.log(e.message, severity: "INFO") }
    step log_error_code { sys.log(data: e.code, severity: "INFO") }
    step what_to_repeat {
        if e.code == 202 { return true }
    }
    step otherwise { return false }
}
''',

    "subworkflow": '''
workflow main() {
    step first { some_output = hello("Kristof") }
    step second { return some_output }
}

workflow hello(input) {
    step first { return "Hello " + input }
}
''',

    "step_switch_embedded": '''
step step1 { a = 1 }
step step2 {
    if a == 1 {
        step stepA { a = a + 7 }
        step stepB { return "increase a to:" + string(a) }
    }
}
step step3 { return "default a=" + string(a) }
''',

    "array": '''
step define {
    array = ["foo", "ba", "r"]
    result = ""
    i = 0
}
step check_condition {
    if len(array) > i { goto iterate } else { goto exit_loop }
}
step iterate {
    result = result + array[i]
    i = i + 1
    goto check_condition
}
step exit_loop { return {concat_result: result} }
''',

    "step_conditional_jump": '''
step first_step { first_result = http.get("https://www.example.com/callA") }
step where_to_jump {
    if first_result.body.SomeField < 10 {
        goto small
    } else if first_result.body.SomeField < 100 {
        goto medium
    } else {
        goto large
    }
}
step small { http.get("https://www.example.com/SmallFunc"); return }
step medium { http.get("https://www.example.com/MediumFunc"); return }
step large { http.get("https://www.example.com/LargeFunc"); return }
''',

    "http_post": '''
step send_message {
    the_message = http.post("https://www.example.com/endpoint",
                            body: {some_val: "Hello World", another_val: 123})
}
step return_value { return the_message.body }
''',

    "dictionary": '''
step createMap {
    dynamicKey = "MiddleName"
    myMap = {
        FirstName: "John",
        [dynamicKey]: "Apple",
        LastName: "Smith",
        Age: 26,
        Address: {
            Street: "Flower Road 12",
            City: "Superville",
            Country: "Atlantis",
        },
    }
}
''',

    "parallel_error_handling": '''
step catchErrors {
    try {
        step failOdd {
            parallel for num in 0..5 {
                step checkEven {
                    if num % 2 != 0 { raise "how odd!" }
                }
            }
        }
    } except e {
        step log { sys.log(e) }
        step returnError { return e }
    }
}
''',

    "poll_bigquery_job_manual": '''
workflow main() {
    step init { project_id = sys.get_env("GOOGLE_CLOUD_PROJECT_ID") }
    step startQuery {
        queryResponse = googleapis.bigquery.v2.jobs.query(projectId: project_id, body: {
            useLegacySql: false,
            query: "SELECT * FROM `bigquery-public-data.usa_names.usa_1910_2013` LIMIT 10",
        })
    }
    step getJobId { jobId = queryResponse.jobReference.jobId }
    step pollingLoop {
        step checkStatus {
            jobStatus = googleapis.bigquery.v2.jobs.getQueryResults(
                projectId: project_id, jobId: jobId, timeoutMs: 10000)
        }
        step checkIfDone {
            if jobStatus.jobComplete { return jobStatus }
        }
        step wait {
            sys.sleep(5)
            goto checkStatus
        }
    }
}
''',

    "args": '''
workflow main(args) {
    step step1 { outputVar = "Hello " + args.firstName + " " + args.lastName }
    step step2 { return outputVar }
}
''',
}


@pytest.mark.parametrize("name", sorted(CASES))
def test_matches_official_sample(name):
    official = yaml.safe_load((TESTS / "official" / f"{name}.workflows.yaml").read_text())
    compiled = compile_data(CASES[name])
    if isinstance(official, list):     # the sample uses the steps-only form
        compiled = compiled["main"]["steps"]
    assert normalize(compiled) == normalize(official)


def test_every_fixture_has_a_port():
    fixtures = {p.name.replace(".workflows.yaml", "") for p in (TESTS / "official").glob("*.workflows.yaml")}
    assert fixtures == set(CASES)
