/*==============================================================================

  Copyright (c) The Intervention Centre
  Oslo University Hospital, Oslo, Norway. All Rights Reserved.

  See COPYRIGHT.txt
  or http://www.slicer.org/copyright/copyright.txt for details.

  Unless required by applicable law or agreed to in writing, software
  distributed under the License is distributed on an "AS IS" BASIS,
  WITHOUT WARRANTIES OR CONDITIONS OF ANY KIND, either express or implied.
  See the License for the specific language governing permissions and
  limitations under the License.

  This file was originally developed by Rafael Palomar (The Intervention Centre,
  Oslo University Hospital) and was supported by The Research Council of Norway
  through the ALive project (grant nr. 311393).

==============================================================================*/

#include "vtkSlicerCircleLogic.h"

// Circle MRML includes
#include "vtkMRMLMarkupsCircleNode.h"

// Circle VTKWidgets includes
#include "vtkSlicerCircleWidget.h"

// MRML includes
#include <vtkMRMLScene.h>

// Markups logic includes
#include <vtkSlicerMarkupsLogic.h>

// Markups MRML includes
#include <vtkMRMLMarkupsDisplayNode.h>

// VTK includes
#include <vtkObjectFactory.h>

//----------------------------------------------------------------------------
vtkStandardNewMacro(vtkSlicerCircleLogic);

//---------------------------------------------------------------------------
vtkSlicerCircleLogic::vtkSlicerCircleLogic() {}

//---------------------------------------------------------------------------
vtkSlicerCircleLogic::~vtkSlicerCircleLogic() = default;

//---------------------------------------------------------------------------
void vtkSlicerCircleLogic::PrintSelf(ostream& os, vtkIndent indent)
{
  this->Superclass::PrintSelf(os, indent);
}

//-----------------------------------------------------------------------------
void vtkSlicerCircleLogic::RegisterNodes()
{
  vtkMRMLScene* scene = this->GetMRMLScene();
  if (!scene)
  {
    vtkErrorMacro("RegisterNodes failed: invalid scene");
    return;
  }

  vtkSlicerMarkupsLogic* markupsLogic = vtkSlicerMarkupsLogic::SafeDownCast(this->GetModuleLogic("Markups"));
  if (!markupsLogic)
  {
    vtkErrorMacro("RegisterNodes failed: invalid markups module logic");
    return;
  }

  vtkNew<vtkMRMLMarkupsCircleNode> markupsCircleNode;
  vtkNew<vtkSlicerCircleWidget> circleWidget;
  markupsLogic->RegisterMarkupsNode(markupsCircleNode, circleWidget);
}
