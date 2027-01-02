# Record an experiment

This guide takes one experiment from a blank notebook entry to a witnessed
record, in Iki's web app. The example is a pH check of a 1 M Tris-HCl stock
before the lab uses it. You need Editor access to the project. A colleague
with the **Notebook reviewer** role witnesses the entry.

## Start the entry

1. Open your project and choose **Notebook**.
2. Choose **New entry**, then **Blank experiment**. In a notebook with no
   entries yet, **Write the first entry** opens the same dialog.
3. Give it a **Title**, such as "1 M Tris-HCl pH 8.0, stock TUB-000412, pH
   check". Under **Kind of entry**, choose **Experiment**: work done by a
   method it names.
4. Choose **Create and start writing**.

Iki makes the entry as a draft, with an ID such as NBK-000031, and opens it
with the editor ready. It autosaves as you type. The draft stays editable
until it's signed.

If your lab keeps the protocol in Iki, choose **New entry**, then **Run a
protocol…** instead. The entry follows the protocol's version in effect
today, with its steps.

## Record the method

On the entry's **Method** card, choose **Change**. Then:

- For a protocol kept outside Iki, choose **An outside controlled protocol**.
  Fill in **Protocol ID or link**, such as SOP-0042 or its address in your
  document system, and its **Revision**, such as C. Iki needs both: an entry
  that cites a protocol without its revision can't be signed.
- For a new method with no protocol yet, choose **No established method** and
  say why. The method is then the one written in the entry.

Choose **Save method**. The card now says which method and revision you
followed, and whoever signs the entry signs that too.

## Write, and mention what you used

Type your notes in the editor. To add a block, choose **Insert**, or type
**/** in an empty line. **Text**, **Checklist**, **Image** and **File** are
there, with tables and records.

To name a record, type **@** and the start of its ID or name, such as
TUB-000412, then choose it from the list. The mention links to the record, so
a reader can open the stock you tested. To show a record's key values in the
entry, choose **Insert**, then **Record, run or file**. Iki pins it as it is
at the signing checkpoint, so the signature covers what you saw.

## Register a sample, if you need one

Register the aliquot you take as a sample when your lab tracks what's drawn
from its stocks.

1. On the project's page, choose **New**, then **Entity**. Under **Type**,
   type "sample" and choose **Plain sample**. Choose **Continue**.
2. Under **Source**, choose the tube or lot it's drawn from. It must be in Iki
   already: if it isn't, register the tube the same way, then the sample.
3. Name the work it's for in **Purpose**, such as this entry, NBK-000031. Use
   **Run** instead when the work is an action run. A sample has one or the
   other, never both.
4. Give it a **Name** if you like, such as "pH aliquot of TUB-000412". Search
   finds it by that name. Choose **Create plain sample**.

The sample starts as **Awaiting draw**. To record the draw, open the tube and
choose **Draw** under its **Volume**. Enter **How much** you took, choose the
sample under **Used in**, and scan the tube's label. Someone with the
Coordinator or Analyst lab role then chooses **Set Status** on the sample and
sets it to **Received**. A project Admin gives those roles under **Members**,
with **Lab roles**. The [samples plugin](../../plugins/samples/README.md) says
when to use a **Reviewed sample** instead.

## Attach the instrument file

Export the meter's readings, such as a CSV, and choose **Insert**, then
**File**. Choose **Upload new ones**, pick the file, and say **When its data
was acquired**. Choose **Upload it**.

The file is kept with the entry, with its size and SHA-256 checksum. Choose
**Preview** to read a table such as a pH meter's CSV without leaving the
entry. The [instrument file support](instrument-file-support.md) table shows
what Iki reads from each instrument's files.

## Add a table

Iki has two kinds of table. Choose the one that fits.

- A **Working table** holds the entry's own numbers, such as each reading's
  aliquot, volume, temperature and pH. Give a column a unit when you add it,
  or later under its column actions, **Edit column…**. Then type a value with
  its unit, such as "0.5 mL" in a column of μL, and Iki converts it exactly.
  A column without a unit takes plain numbers only. Record the temperature
  with each reading: a Tris buffer's pH falls as it warms.
- A **Result table** turns each row into a record of one type, linked to the
  row it came from. It asks for the **Record type** first, then its columns.
  Choose **Submit results** when the rows are ready. Use it when each row
  should be a record of its own, such as one plain sample per aliquot. A
  plate reader's readings come in through the plate's reader file instead, as
  the [dose-response guide](first-dose-response-assay.md) shows.

## Checkpoint the entry

Choose **Checkpoint now** on the editor's toolbar, or press Ctrl+S (⌘S on a
Mac). The checkpoint makes a numbered revision, listed under **History and
differences**. Signing needs a revision, and search finds only what's in one.
The note under the toolbar then says everything written there is in that
revision.

## Name a reviewer

On the **Reviewers** card, choose **Name reviewer** beside **Witnessed**.
Type a name or email address under **Reviewer**. Iki offers only people who
can witness this entry: someone with the **Notebook reviewer** role who
didn't create or edit it. Set a **Due date** if you need one, and choose
**Name reviewer**.

Your reviewer is told in their Inbox, and finds the entry under **My work**,
on **Reviews**. [Assign a reviewer](review-assignments.md) has more on
reviewers and due dates.

## The witness signs

Your reviewer opens the entry from **My work** and reads the revision. On the
**Signatures** card, under **Review: Witnessed**, they choose **Sign**. The
dialog says which revision they sign. If they haven't signed in Iki before,
they tick **I agree**. They choose **Sign in again to sign**, sign in, and come
back to the entry.

The entry is now **Witnessed** and locked. To add to it later, choose **Amend
with a signed addendum**.

If the Sign button is off, the reason is beside it. For example, "Give the
exact revision and identifier of each outside notebook entry and protocol you
cite." The witness can leave a comment on the entry. Put it right, choose
**Checkpoint now**, and they sign the new revision.

Your lab's admin chooses how the project's entries are signed. With
**Author sign-off**, you sign the entry yourself. With **Regulated QC**, you
submit it, a reviewer reviews it, and QA releases it. The steps above are the
**Research** flow, where a witness signs.
