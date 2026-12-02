Feature: Reclaiming space, reversibly

  Nothing is deleted. Reclaiming moves paths into a quarantine directory beside a
  manifest recording where each came from, and `undo` puts them back. Emptying
  quarantine is a separate act the person performs, with the whole plan in front
  of them and no agent involved.

  A tool that decides what to delete from a model's judgement has to be
  reversible, because the judgement is sometimes wrong — that is the whole reason
  the verdicts exist.

  Background:
    Given a machine that looks like a developer's Mac
    And the machine has been surveyed

  Scenario: Approving an item moves it out of the way rather than deleting it
    When I reclaim "Sites/client-app/node_modules"
    Then "Sites/client-app/node_modules" is gone from where it was
    And it is sitting in quarantine
    And nothing was deleted

  Scenario: Undo puts everything back exactly where it came from
    When I reclaim "Sites/client-app/node_modules"
    And I undo
    Then "Sites/client-app/node_modules" is back where it was
    And it still holds everything it held before
    And quarantine is empty

  Scenario: Reclaiming reports what it actually freed
    When I reclaim "Sites/client-app/node_modules"
    Then it reports freeing the size of "Sites/client-app/node_modules"

  Scenario: What a proposal excludes is left exactly where it is
    Given a project "app" with a big "logs" folder and "config/local/keep.txt"
    And in "app" a link to "keep.txt", and a link into a folder that nobody may read
    And the row "the rest of app", which leaves "config/local/keep.txt" alone
    And after that survey a folder "new-idea" appears in "app"
    When I put that row in the basket and empty it
    Then "keep.txt", the two folders above it and "new-idea" never moved
    And both links are in the Trash as links
    And everything else the survey saw is in the Trash, each thing with its own line in the record
    When a link to nowhere appears where "logs" was, and I undo
    Then that link is untouched, "logs" is still in the Trash with its line, and the answer says why
    And everything else is back, and both links point where they did

  Scenario: A folder that became a link after the survey is not followed
    Given a project "app" with a "config" folder, and the row "the rest of app"
    And after that survey "config" is replaced by a link to a folder elsewhere
    When I put that row in the basket and empty it
    Then nothing behind that link moved

  Scenario: Taking loose files takes only the files the survey saw
    Given Downloads holds "dataset-export.zip", "invoice-2023.pdf" and a project "old-site" with its own "node_modules"
    And I survey Downloads itself, and "loose files in Downloads" is judged to rebuild itself
    And after that a link and a folder "new-idea" appear in Downloads
    When I put the rows "loose files in Downloads" and "node_modules" in the basket
    Then the basket shows the size of those files and of node_modules, not of all of Downloads
    When I empty the basket
    Then every loose file is in the Trash, and so is "node_modules", each with its own line in the record
    And the rest of "old-site", the link and "new-idea" never moved
    And both rows are gone, and the list, the map and the totals shrank by what moved
    When I undo
    Then everything is back where it was, with no new folder beside it

  Scenario: Something irreplaceable is moved aside like anything else, and recorded as what it is
    When I reclaim ".ssh"
    Then ".ssh" is gone from where it was
    And the manifest records ".ssh" as irreplaceable
    When I undo
    Then ".ssh" is back where it was

  Scenario: Reclaiming uses the bin this machine already has
    When sift picks where reclaimed things go
    Then it is a bin the desktop already empties, not one we invented

  Scenario: Emptying that bin outside sift does not break undo
    When I reclaim "Sites/client-app/node_modules"
    And the bin is emptied by something other than sift
    And I undo
    Then it says what it could not bring back
    And "Sites/client-app/node_modules" is gone from where it was

  Scenario: Two reclaims are both remembered
    When I reclaim "Sites/client-app/node_modules"
    And I reclaim "Library/Caches"
    Then quarantine holds 2 items

  Scenario: Undo brings back everything, not just the last one
    When I reclaim "Sites/client-app/node_modules"
    And I reclaim "Library/Caches"
    And I undo
    Then "Sites/client-app/node_modules" is back where it was
    And "Library/Caches" is back where it was
    And quarantine is empty

  Scenario Outline: What cannot move whole stays whole, and the receipt says why
    Given <what is in the way>
    When I put "<what I take>" in the basket
    And I empty the basket
    Then every file that was in "<what I take>" is still there, with the same contents
    And no copy of it is in the Trash
    And the record has no line for it
    And the receipt says in words that it <reason>

    Examples:
      | what I take                   | what is in the way                                           | reason                                  |
      | Downloads                     | macOS lets nobody move or delete the Downloads folder itself | is protected by macOS                   |
      | Sites/client-app/mockups      | nobody may change the folder Sites/client-app                | sits in a folder that cannot be changed |
      | USB stick/old photos          | the stick is another disk, and one photo on it is locked     | is on another disk                      |
      | .Trash                        | the Trash itself is in the survey                            | cannot be moved into itself             |
      | Library/Caches                | sift cannot write its record                                 | could not be written down               |
      | .sift                         | it holds sift's own record                                   | could not be written down               |
