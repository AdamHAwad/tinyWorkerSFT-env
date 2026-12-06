# 1. The big picture

Read this first. It uses no code. Every term in **bold** is also in the [glossary](glossary.md).

## What we are trying to make

A small AI model, small enough to run on a laptop, that can do real office chores for a person: find an email, move a meeting, fix a number in a spreadsheet, draft a reply.

Big models can already do much of this. Small ones mostly cannot yet. The project teaches a small model by showing it many examples of a big model doing the work well. The big model is the **teacher**, the small one is the **student**, and a recorded example of the teacher working is a **trace**.

## How an AI model "does" anything

A language model only produces text. To act, it is given **tools**: named actions with a description and a list of inputs, such as "create_draft: saves an email draft; takes a recipient, a subject, and a body".

When the model wants to act, it writes a **tool call**: the tool's name and the inputs, in a fixed format. A program around the model sees that, really performs the action, and hands the result back to the model as text. The model reads the result and decides what to do next. This loop of think, call a tool, read the result, repeat, is what people mean by an **agent**.

The program around the model is the **harness**. Ours is called **Pi**. Think of the model as a person on the phone who can only talk, and the harness as their assistant in the office who presses the buttons they ask for and reads back what happened.

## Where the tools come from

Google publishes official servers that offer Workspace actions to AI assistants: 9 servers (Gmail, Drive, Calendar, Tasks, Sheets, Chat, Slides, People, Docs) with 93 tools between them. They speak a common language for offering tools to AI models called **MCP** (Model Context Protocol). Any harness that speaks MCP can connect to them.

The exact wording of those 93 tools matters a great deal. The description of a tool is the only thing the model knows about it. A model trained on one wording and tested on another is being tested on something it never saw. So we copy Google's definitions exactly, and we call that copy the **contract**. Three of them are far too long for a small model to read, so those are shown to the model with part of Google's text deleted (a **trim**), and the same shortened form is used everywhere: in training, in testing, and in real use.

## Why we need a pretend Google

We cannot train or test on real accounts: it would be slow, impossible to repeat, and dangerous (a confused model could email real people). We need a Google that:

- runs on a laptop with no internet,
- can be reset to the exact same starting point every time,
- lets us look inside afterwards to see what changed.

That is the **mock**. It offers the same 93 tools with the same wording, and behind them it keeps a pretend account in memory. If the model calls "create a draft", a draft now exists in the pretend account, and a later "list drafts" will show it. That memory is what makes it **stateful**, and it is what lets us check the work.

The pretend account itself, one made-up person's mail, calendar, files, chats, tasks, and contacts at one moment in time, is a **world**.

## How we know whether the work was done

A **task** is a request a real person might type, tied to a world: "Put a reminder on my list to renew the licence by Friday."

Each task comes with a **verifier**: a small program that looks at the world before and after and answers one question, yes or no. Did the reminder appear, on the right list, with the right date, and did nothing else get broken?

There is no partial credit and no judging of writing style. The only number we report is **tasks completed out of tasks attempted**. That choice is deliberate: a person does not care how elegant the attempt was if the meeting was not moved.

One run of one task, from the request to the verdict, is an **episode**.

## Two environments that must be the same one

There are two uses of all this:

- **Testing.** Give the student model tasks it has never seen and count how many it completes. That test set is held out: it lives in a different repository and nobody on the training side sees it.
- **Training.** Let the teacher model work through other tasks, keep the traces where it succeeded, and train the student on them.

For the test to be fair and the training to be useful, everything the model can see must be the same in both: the same tools with the same wording, the same instructions, the same harness started the same way, the same behaviour from the pretend Google. This sameness is called **parity**, and this repository exists so the training side can have it. `docs/05-building-the-training-environment.md` goes through it item by item.

What must be *different* between the two is the content: the people, their data, and the requests. Otherwise the student has simply seen the exam.

## The whole thing as one picture

```
   a person's request
          |
          v
   +-------------+   tool calls    +------------------+
   |   Pi (the   | --------------> |  the mock        |
   |   harness)  | <-------------- |  (pretend Google)|
   |      ^      |   results       |  holding a world |
   |      |      |                 +------------------+
   |   the model |                          |
   +-------------+                          v
          |                        world before / after
          v                                 |
     the model's reply  ----------------->  verifier  -->  pass or fail
```

Next: [one episode, step by step](02-one-episode-step-by-step.md).
