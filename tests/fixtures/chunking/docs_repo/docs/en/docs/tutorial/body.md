Text before the first heading, long enough to be its own section. It explains what this page is about, why it matters to the reader, and how the rest of the page is organized into sections.

# Request Body { #request-body }

When you need to send data from a client (let's say, a browser) to your API, you send it as a **request body**. A request body is data sent by the client to your API.

## Import Pydantic's `BaseModel` { #import-pydantics-basemodel }

{* ../../docs_src/body/tutorial001.py hl[2] *}

## Create your data model

Then you declare your data model as a class that inherits from `BaseModel`. Use standard Python types for all the attributes, and give defaults to the ones that are optional.

```Python
# Not a heading: this is inside a code fence
class Item(BaseModel):
    name: str
```

{!> ../../docs_src/body/tutorial002.py!}

{* ../../docs_src/body/missing.py *}

### Details

#### A smaller heading that does not start a section

More text in the details section, long enough that it is not merged into the section before it, with a few more words, and then a few more after that so the estimate clears the bar comfortably.

## Create your data model

A repeated heading gets a numbered anchor, so both sections keep unique IDs in the page, which matters for citations, because a citation must point at exactly one section of exactly one page.
