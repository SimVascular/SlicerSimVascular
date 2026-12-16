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

==============================================================================*/

#include "vtkMRMLMeasurementCircleRadius.h"

// Circle MRML includes
#include "vtkMRMLMarkupsCircleNode.h"

// VTK includes
#include <vtkObjectFactory.h>

vtkStandardNewMacro(vtkMRMLMeasurementCircleRadius);

//----------------------------------------------------------------------------
vtkMRMLMeasurementCircleRadius::vtkMRMLMeasurementCircleRadius()
{
  this->SetUnits("mm");
  this->SetPrintFormat("%-#4.4g%s");
}

//----------------------------------------------------------------------------
vtkMRMLMeasurementCircleRadius::~vtkMRMLMeasurementCircleRadius() = default;

//----------------------------------------------------------------------------
void vtkMRMLMeasurementCircleRadius::PrintSelf(ostream& os, vtkIndent indent)
{
  Superclass::PrintSelf(os, indent);
}

//---------------------------------------------------------------------------
void vtkMRMLMeasurementCircleRadius::Compute()
{
  if (!this->InputMRMLNode)
  {
    this->LastComputationResult = vtkMRMLMeasurement::InsufficientInput;
    return;
  }

  vtkMRMLMarkupsCircleNode* circleNode = vtkMRMLMarkupsCircleNode::SafeDownCast(this->InputMRMLNode);
  if (!circleNode)
  {
    vtkErrorMacro("Compute: Markup type not supported by this measurement: " << this->InputMRMLNode->GetClassName());
    this->ClearValue(vtkMRMLMeasurement::InsufficientInput);
    return;
  }

  if (circleNode->GetNumberOfDefinedControlPoints(true) != circleNode->GetRequiredNumberOfControlPoints())
  {
    vtkDebugMacro("Compute: Circle node does not have its required control points yet ("
      << circleNode->GetNumberOfDefinedControlPoints(true) << " found)");
    this->LastComputationResult = vtkMRMLMeasurement::InsufficientInput;
    return;
  }

  this->SetValue(circleNode->GetRadiusWorld(), "radius");
}
