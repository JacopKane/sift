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

  Scenario: What became a link after the survey does not go as "the rest of app"
    Given a project "app" with a "config" folder, and the row "the rest of app"
    And after that survey "README.md" and "src" are replaced by links, and a new link "latest" appears
    When I put that row in the basket and empty it
    Then "README.md" and "src" stay as links, and the receipt says that they are not what the survey saw
    And "latest" is in the Trash as a link, with everything else of that row

  Scenario Outline: A thing that is taken whole stays when it has become something else
    Given a <kind> "backup" in Sites, with a row of its own
    And its row is in the basket, and after that "backup" has become <something else>
    When I empty the basket
    Then "backup" never moved, and the receipt says that it is no longer what the survey saw
    And the same happens when I take it as the button on an Ask answer does
    When "backup" is a <kind> again, with new contents, and I take its row
    Then "backup" is in the Trash with its new contents

    Examples:
      | kind   | something else               |
      | file   | a folder of photos           |
      | file   | a link to another file       |
      | file   | a pipe                       |
      | folder | a file                       |
      | folder | a link to a folder elsewhere |

  Scenario: A pipe that I pick by itself moves like anything else
    Given Downloads with the pipes "player.pipe" and "old.pipe"
    And I survey Downloads, and after that "old.pipe" has become a file
    When I take both, as the button on an Ask answer does, and empty the basket
    Then "player.pipe" is in the Trash as the same pipe
    And "old.pipe" never moved, and the receipt says that it is no longer what the survey saw
    When I undo
    Then "player.pipe" is back, and still the same pipe

  Scenario: A link that I survey is followed, and a pipe in it is called what it is
    Given a link "My downloads" to Downloads, with a pipe among the loose files there
    And I survey "My downloads", and its loose files and its folder "trip" are judged to rebuild themselves
    When I put both rows in the basket and empty it
    Then "trip" and every loose file are in the Trash, and the link is where it was
    And only the pipe stayed, and the receipt says that it is not an ordinary file
    When I undo
    Then everything is back where it was, with no new folder beside it

  Scenario Outline: A surveyed folder that leads somewhere else by now is not followed
    Given a link "My downloads" to Downloads, with a pipe among the loose files there
    And a link "Old Mac" to the folder that holds Downloads
    And I survey "<surveyed>", and its loose files and its folder "trip" are judged to rebuild themselves
    And after that "<replaced>" is replaced by <something else> with the same names in it
    When I put both rows in the basket and empty it
    Then nothing in there moved, and the receipt says that it is no longer what the survey saw

    Examples:
      | surveyed          | replaced     | something else           |
      | Downloads         | Downloads    | a link to another folder |
      | My downloads      | My downloads | a link to another folder |
      | My downloads      | My downloads | a real folder            |
      | Old Mac/Downloads | Old Mac      | a link to another folder |
      | Old Mac/Downloads | Old Mac      | a real folder            |

  Scenario: A surveyed folder that has become a file does not go
    Given I survey Downloads itself and put the whole of it in the basket, which no button does
    And after that it is replaced by a file
    When I empty the basket
    Then that file never moved, and the receipt says that it is no longer what the survey saw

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
      | Library/Caches                | the disk that holds the record is full                       | could not be written down               |
      | Library/Caches                | nobody may look into the Trash                               | has no safe place in the Trash          |
      | .sift                         | it holds sift's own record                                   | holds sift's own record                 |
      | .sift/manifest.json           | it is sift's own record                                      | holds sift's own record                 |

  Scenario: Stopping sift hard in the middle of an emptying loses nothing
    Given Downloads with 5,000 loose files, and their row in the basket
    When I empty it, and sift is killed as soon as the first files are in the Trash
    Then more than 0 and fewer than 5,000 files have moved
    And every file is in its old place, or in the Trash with its line
    When I start sift again and undo
    Then all 5,000 files are back

  Scenario Outline: Two running sifts wait for each other
    Given a sift that is emptying 5,000 loose files, and the first ones are in the Trash
    When <someone else> <does this>
    Then that waits until the emptying is done
    And every file is in its old place, or in the Trash with its line
    And at the end <what I find>

    Examples:
      | someone else                 | does this            | what I find                                         |
      | a second sift                | empties node_modules | both emptyings in the record, and Undo returns both |
      | a second sift                | undoes               | all 5,000 files back, and no line left              |
      | another tab of the same sift | undoes               | all 5,000 files back, and no line left              |

  Scenario: A basket that two tabs empty at the same time is emptied once
    Given a sift that is emptying 5,000 loose files, and the first ones are in the Trash
    When another tab of the same sift puts node_modules in the basket, and empties it too
    Then that waits until the emptying is done
    And what the second emptying moved is node_modules, and nothing else was tried twice
    And every file is in its old place, or in the Trash with its line

  Scenario Outline: Two sifts that both had to wait do not erase each other
    Given another sift is busy with the record
    When a sift empties "Library/Caches", another one <does this>, and both have to wait
    Then both things are in their old place, or in the Trash with their line

    Examples:
      | does this            |
      | empties node_modules |
      | undoes               |

  Scenario: The record of an older sift still works, also while that sift runs
    Given an older sift moved client-app's "node_modules" to the Trash
    And this sift then moved "Library/Caches"
    And the older sift, still running, then moved old-project's "target"
    When I undo in this sift
    Then each of the three is back where it was, or the answer says why not
    And the older sift's own record file is exactly as the older sift left it

  Scenario: When an older record names one place in the Trash twice, the newest line counts
    Given an older sift moved client-app's "node_modules" to the Trash
    And the Trash was emptied, and the older sift put another-app's "node_modules" in the same place
    And npm install made a new "node_modules" in another-app
    When I undo in this sift
    Then nothing of another-app's is in client-app, and its old "node_modules" is still in the Trash

  Scenario: A project goes back before what was taken out of it, also from an older record
    Given an older sift moved another "client-app" to the Trash, and then the Trash was emptied
    And the older sift moved "Sites/client-app/node_modules", and then "Sites/client-app" to the same place
    When I undo in this sift
    Then client-app is back where it was, with its node_modules in it

  Scenario: A broken record of an older sift is left as it is, and sift says so
    Given an older sift left a record file that is broken
    When I reclaim "Sites/client-app/node_modules"
    Then "Sites/client-app/node_modules" is gone from where it was
    And the receipt says that nothing was taken over from the older record
    When I undo
    Then "Sites/client-app/node_modules" is back where it was
    And the answer to that says it too
    And the older sift's own record file is exactly as the older sift left it

  Scenario: When sift's own record is broken, nothing moves and nothing is written
    Given I reclaimed "Sites/old-project/target", and after that sift's record was damaged
    When I reclaim "Library/Caches"
    And I undo
    Then "Library/Caches" is back where it was
    And "Sites/old-project/target" is gone from where it was
    And both answers say that the record could not be read, and it is as the damage left it
