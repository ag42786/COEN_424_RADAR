from dotenv import load_dotenv
import boto3

load_dotenv()

client = boto3.client("bedrock-runtime", region_name="us-east-1")
response = client.converse(
    modelId="global.anthropic.claude-sonnet-4-6",
    messages=[
        {
            "role": "user",
            "content": [{"text": "Can you explain the features of Amazon Bedrock?"}],
        }
    ],
)

print(response)