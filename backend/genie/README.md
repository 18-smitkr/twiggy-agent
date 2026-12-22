# Genie Gemini configuration

Genie uses the Google `google-genai` Python SDK and the Gemini Interactions API. The default model is `gemini-helium`; set `GEMINI_MODEL` to override it. Set `GEMINI_API_KEY` in the backend environment before calling the client or running `python manage.py test_gemini_connection`.

The client request uses `client.interactions.create(model=..., input=...)`, as in Google's [Gemini Helium model documentation](https://aistudio.google.com/docs/models/gemini-helium) and [Python getting-started guide](https://aistudio.google.com/docs/get-started).
