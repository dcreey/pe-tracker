# Illinois Secretary of State business data (LLCs and corporations)

Free bulk files published under the Business Data Transparency Act (P.A. 102-0049): <https://www.ilsos.gov/data/bus-serv-home.html>.

**Why:** LLC *managers* and *registered agents*, and corporation *officers / agents / stock*, can show a corporate owner or management company behind a practice that has no website, or one whose name appears only in a privacy policy.

**Getting the files.** The host (`apps.ilsos.gov`) refuses plain HTTP clients and headless browsers (bot protection), and we do not work around that. Download by hand, about monthly (the state refreshes daily), into `data/raw/ilsos/`, keeping the file names:

| LLC | Corporation |
| --- | --- |
| `llcallmst.zip` Master | `cdxallmst.zip` Master |
| `llcallmgr.zip` Managers | `cdxallagt.zip` Agent |
| `llcallagt.zip` Agent | `cdxallarp.zip` Annual Report (officers) |
| optional: `llcallnam`, `llcallase`, `llcallold`, `llcallarp`, `llcallser` | optional: `cdxallnam`, `cdxallaon`, `cdxallstk`, `cdxalloth` |

Field layouts: [LLC](https://www.ilsos.gov/content/dam/data/bs/proc_llc_data.pdf), [corporation](https://www.ilsos.gov/content/dam/data/bs/proc_corp_data.pdf).

`pipeline ilsos` tries the automated download and, when refused, says what to do. The raw folder is excluded from the cloud upload.
