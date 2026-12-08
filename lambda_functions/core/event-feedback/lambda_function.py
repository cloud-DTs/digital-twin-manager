import os
import json
import boto3
from datetime import datetime, timezone


DIGITAL_TWIN_NAME = os.environ["DIGITAL_TWIN_NAME"]
AWS_REGION = os.environ["AWS_REGION"]

iot_data_client = boto3.client("iot-data", region_name=AWS_REGION)


def lambda_handler(event, context):
    print("Hello from Event-Feedback!")
    print("Event: " + json.dumps(event))

    e = event["event"]["e"]
    result_from_lambda_a = event["fromA"]
    feedback = e["action"]["feedback"]

    if feedback["type"] == "attribute":
        # write the value into the attribute of the device, like a reading of that device
        value = result_from_lambda_a if feedback["payload"] == "action-result" else feedback["payload"]
        message = {
            "iotDeviceId": feedback["iotDeviceId"],
            "time": datetime.now(timezone.utc).isoformat(timespec="milliseconds").replace("+00:00", "Z"),
            feedback["attribute"]: value,
        }
        iot_data_client.publish(
            topic=f"{DIGITAL_TWIN_NAME}/iot-data",
            qos=1,
            payload=json.dumps(message)
        )

    elif feedback["type"] == "mqtt":
        topic = feedback.get("topic", None) or f"{DIGITAL_TWIN_NAME}-{feedback.get("iotDeviceId", None)}"

        if feedback["payload"] == "action-result":
            message = result_from_lambda_a
        else:
            message = feedback["payload"]

        iot_data_client.publish(
            topic=topic,
            qos=1, # quality of service - deliver at least once
            payload=json.dumps(message)
        )
