Feature: What the browser can do

  The page needs three things the survey alone does not give it: somewhere to
  collect what you have chosen, a way to see the same file twice, and a way to
  analyse a folder the server never walked.

  Background:
    Given a machine that looks like a developer's Mac

  Scenario: The browser collects things and empties them in one go
    When the browser surveys the machine
    And the browser baskets "Sites/client-app/node_modules"
    And the browser empties the basket
    Then the response says what was freed
    And "Sites/client-app/node_modules" is gone from where it was
    And the browser can undo it

  Scenario: What was reclaimed is gone from what the browser is looking at
    When the browser surveys the machine
    And the browser baskets "Sites/client-app/node_modules"
    And the browser empties the basket
    Then the plan it gets back no longer offers it
    And the map it gets back no longer draws it
    And the totals came down by what was freed
    And nothing is counted twice in what comes back

  Scenario: The browser can bin anything, and is told what it is binning
    When the browser surveys the machine
    And the browser baskets ".ssh"
    Then the basket says it cannot be replaced
    When the browser empties the basket
    Then ".ssh" is gone from where it was

  Scenario: A page that is loaded again shows the basket that sift holds
    Given the page is open in two tabs, and I put "Sites/old-project/target" in the basket in the second
    When I load the first tab again
    Then it shows that "target" is in the basket, with its size and what it was judged to be
    When I empty the basket in the first tab, and put "Library/Caches" in it in the second meanwhile
    Then the answer to the first tab shows "Library/Caches" in the basket, and nothing else

  Scenario Outline: An old tab empties nothing when the basket changed in another tab
    Given two tabs that both show "<row>" in the basket
    And since then, in the second tab, <what happened>
    When I press Empty in the first tab
    Then it is told that the basket changed in another tab, and nothing moved
    And the answer shows the basket as the second tab left it
    When I look at that basket in the first tab, and press Empty again
    Then everything that basket shows is in the Trash, and everything else is where it was

    Examples:
      | row                 | what happened                                                        |
      | node_modules        | I put "target" in the basket too                                     |
      | target              | I surveyed and picked it again after it grew                         |
      | the rest of app     | I surveyed and picked it again after its film went to another folder |
      | loose files in trip | I put the whole of trip in the basket, which has the same size       |

  Scenario: A page that does not say what it shows empties nothing
    Given two tabs that both show "node_modules" in the basket
    When I press Empty in a page that was open before sift was updated
    Then it is told to load the page again, and nothing moved
    When I empty the basket in the first tab, and press Empty in that old page again
    Then "node_modules" moved once, and the old page is told that nothing was left to move

  Scenario: A request that names one thing twice empties nothing
    Given two tabs that both show "node_modules" in the basket
    When the first tab names it twice as it empties, with a wrong size before the right one
    Then it is told that the basket changed in another tab, and nothing moved

  Scenario: What another tab adds while an emptying waits for its turn stays
    Given two tabs that both show "node_modules" in the basket
    And the second tab is emptying it, and has to wait for another sift
    When I press Empty in the first tab too, and "target" is put in the basket before its turn
    Then the second tab moved "node_modules", and nothing else
    And the first tab is told that the basket changed, and shows only "target", which is where it was

  Scenario: Taking everything out waits for an emptying that has begun
    Given two tabs that both show "node_modules" in the basket
    And the second tab is emptying it, and has to wait for another sift
    When I take everything out in the first tab
    Then that waits too, and it is told that the basket is empty only after "node_modules" moved

  Scenario: One folder that I picked in two spellings counts once
    Given a disk that takes "sites" for "Sites"
    And I put "node_modules" in the basket in a survey of "Sites", and again in one of "sites"
    When I empty that basket
    Then the answer says that 1 thing moved and nothing stayed
    When I press Undo
    Then the answer says that 1 thing came back and nothing stayed

  Scenario: An emptying counts what I picked, not every file in it
    Given I picked "node_modules", "Documents", the contract in Documents, "target" and the loose files in Downloads
    And two of the loose files are locked, and nobody may change the folder that holds "target"
    When I empty all of that
    Then the answer says that 2 things moved, 1 moved only in part and 1 stayed
    And it gives a reason for "target" and for each locked file, and for nothing else
    And the list has no row for what moved, and the row of loose files holds only the two locked ones

  Scenario: Undo tells apart what came back, what could not and what is gone
    Given I emptied "Library/Caches", "node_modules", "target", "Documents" and the loose files in Downloads
    And since then new things are where "node_modules" and one of the loose files were
    And "target" was deleted from the Trash in Finder, and "Documents" was put back by hand
    When I press Undo
    Then the answer says that 1 thing came back, 1 only in part, 1 could not, 1 was in its place already and 1 is gone
    And each reason is about its own thing, and "target" is not among what could not go back
    When I press Undo again
    Then the answer still says what could not go back, and no longer mentions the rest

  Scenario: Undo counts each pick once, whatever became of its files
    Given I emptied the loose files in Downloads and "node_modules"
    And one of the loose files was deleted from the Trash in Finder, and another was put back by hand
    And I emptied a new "node_modules" from the same place
    When I press Undo
    Then the answer says that 1 thing came back, 1 only in part and 1 could not
    And the new "node_modules" is in its place, and the old one is still in the Trash

  Scenario: What is wrong with an older record is not counted as a thing that stayed
    Given an older sift left a record file that cannot be read
    When the browser surveys the machine
    And the browser baskets "Sites/client-app/node_modules"
    And the browser empties the basket
    Then the answer says that 1 thing moved and nothing stayed, and names the older record apart from that
    When I press Undo
    Then the answer says that 1 thing came back and nothing stayed, and names the older record apart from that

  Scenario: A row that is out of date takes nothing
    Given one survey of Downloads is open in two tabs
    And I emptied the row "loose files in Downloads" in the first tab
    When I press + on that same row in the second tab
    Then sift answers that the row is out of date and to survey again
    And the basket is still empty, and "old-site" and everything else in Downloads never moved
    When I take the whole folder "old-site", as the button on an Ask answer does
    Then the whole of "old-site" is in the basket

  Scenario Outline: A tab from before the last survey does not take more than it shows
    Given a project "app" with <what is in it>
    And a tab that shows the row "<row>", which leaves "<kept>" alone
    And "<kept>" is moved away, a second tab surveys and shows "<newer row>", and "<kept>" comes back
    When I press + on that row in the first tab
    Then sift answers that the row is out of date and to survey again
    And the basket is still empty, and nothing in "app" moved
    When the second tab surveys once more, and I press + in the first tab again
    Then that row is in the basket, and emptying it leaves "<kept>" where it is

    Examples:
      | what is in it        | row                | kept             | newer row       |
      | one big film         | the rest of app    | holiday/film.iso | app             |
      | two big films        | the rest of app    | holiday/film.iso | the rest of app |
      | its own node_modules | loose files in app | node_modules     | app             |

  Scenario: One press takes every folder of a row that rebuilds itself
    Given a project "app" with its own node_modules
    And a tab that shows one row "node_modules" for both projects in Sites
    When I press + on that row
    Then the basket shows both folders, each with its own size, and together they are the size of the row
    When I press Empty in that tab
    Then both folders are in the Trash, each with its own line in the record
    And the answer says that 2 things moved and nothing stayed
    And the list has no row "node_modules", and the map and the totals came down by the size of the row
    When I press Undo
    Then the answer says that 2 things came back and nothing stayed
    And both folders are back where they were, with everything they held

  Scenario: A folder that cannot move stays, and its row stays for that folder alone
    Given a project "app" with its own node_modules
    And a tab that shows one row "node_modules" for both projects in Sites
    And since that survey nobody may change the folder "app"
    When I press + on that row
    And I press Empty in that tab
    Then the "node_modules" of "client-app" is in the Trash, and the one of "app" never moved
    And the answer says that 1 thing moved and 1 stayed, and gives a reason for the one of "app" and for nothing else
    And the row "node_modules" is still in the list, for 1 folder, with the size of the one of "app"

  Scenario: A row that cannot be replaced still gives one folder for each press
    Given a project "app" with its own src
    And a tab that shows one row "source" for both projects in Sites
    When I press + on that row
    Then the basket shows one of the two folders, with that folder's own size
    When I press Empty in that tab
    Then that one folder is in the Trash, and the other "src" never moved
    And the row "source" is still in the list, for 1 folder

  Scenario: A tab that shows a row with another number of folders takes nothing
    Given a project "app" with its own node_modules
    And a tab that shows one row "node_modules" for both projects in Sites
    And since then a third project got a "node_modules", "client-app" lost as many bytes of its own, and another tab surveyed again
    When I press + on that row, and so does a page that was open before sift counted folders
    Then sift answers that the row is out of date and to survey again
    And the basket stays empty, and nothing in Sites moved

  Scenario: The browser can ask for duplicates
    Given a file "Downloads/report.pdf" holding "quarterly numbers"
    And a file "Archive/report-final.pdf" holding "quarterly numbers"
    When the browser surveys the machine
    And the browser asks for duplicates
    Then it is told about a set of 2 identical files
    And it is told how much deleting the copies would free

  Scenario: A folder the server never walked can still be analysed
    When the browser sends a dropped folder
    Then it gets back a plan for what was dropped
    And nothing on the server's disk was read

  Scenario: A slow job does not freeze everything else
    Given 12 large files, half of them copies of the other half
    When the browser surveys the machine
    And the browser starts looking for duplicates
    And the browser asks for the page while that is still running
    Then the page comes back before the duplicate scan does

  Scenario Outline: Only sift's own page can make sift act
    Given "node_modules" is in the basket, and an earlier emptying can be undone
    When <who> asks sift to <do what>
    Then sift answers <code>
    And <what happened>

    Examples:
      | who                                               | do what                         | code | what happened                              |
      | https://other.example                             | empty the basket                | 403  | nothing moved                              |
      | https://other.example                             | undo                            | 403  | nothing came back                          |
      | https://other.example                             | survey Downloads with the model | 403  | nothing was read and no model was asked    |
      | an address that only pretends to be this computer | empty the basket                | 400  | nothing moved                              |
      | an address that only pretends to be this computer | survey Downloads with the model | 400  | nothing was read and no model was asked    |
      | sift's own page                                   | empty the basket                | 200  | node_modules is in the Trash with its line |

  Scenario Outline: A link with a folder in it is followed only when no other website sent it
    When <who> sends the browser to sift's page with Downloads in the link
    Then the browser ends on <where>

    Examples:
      | who                                     | where                                 |
      | https://other.example                   | the plain page, which names no folder |
      | a page on another port of this computer | the plain page, which names no folder |
      | the command line, or a typed address    | the page that names Downloads         |
      | sift's own page                         | the page that names Downloads         |
      | a browser too old to say who sent it    | the page that names Downloads         |

  Scenario: No other website can show sift inside its own page
    When a website asks for sift's page
    Then sift tells the browser that no page may put it in a frame
